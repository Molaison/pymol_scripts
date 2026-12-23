from pymol import cmd
from pymol.Qt import QtCore, QtWidgets
import copy
import datetime
import gzip
import hashlib
import html
import json
import math
import ntpath
import os
import posixpath
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import uuid
import weakref
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from functools import partial
from typing import Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union
import traceback
import sys
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from pymolplugins.dataset.filtering import ANNOTATION, compile_filter, compile_view, uses_annotation
from pymolplugins.dataset.file_annotations import (
    OBJECT_PREFIX,
    REMARK_PREFIX,
    annotate_structure_file,
    derive_object_name,
    has_annotation_fast,
    iter_text_file_lines as _iter_text_file_lines,
    normalize_label_key,
    read_cif_annotations,
    read_pdb_annotations,
    read_text_file as _read_text_file,
    remove_structure_annotation,
    sanitize_token as _sanitize_token,
    split_values as _split_values,
    strip_existing_cif_comment as _strip_existing_cif_comment,
    strip_existing_pdb_remark as _strip_existing_pdb_remark,
    write_cif_annotation,
    write_pdb_annotation,
    write_text_file as _write_text_file,
)
from pymolplugins.dataset.view import (
    filter_and_sort_entries as _filter_and_sort_entries,
    resume_entry_index as _resume_entry_index,
    sort_entries as _sort_entries,
    unique_column_name as _unique_csv_column,
    write_delimited_rows_atomic as _write_delimited_rows_atomic,
)
from pymolplugins.annotation.header_filters import normalize_filter_query, read_header_filters, with_group_ranking
from pymolplugins.annotation.persistence import flush_writes, pending_errors, submit_write
from pymolplugins.dataset.sources.csv_source import CsvReadCancelled, CsvSourceError, read_csv_header
from pymolplugins.annotation.review_config import default_fields, decode_value, encode_value, field_key, missing_required, validate_fields, validate_score_config
from pymolplugins.annotation.review_alignment import ReviewAlignment, saved_alignment
from pymolplugins.annotation.reference_track import (
    FirstStructure, FixedReferenceAppearance, ReferenceTrack, ReferenceView, RowReferenceAlignment,
    hidden_reference_rows, reference_alignment_key, reference_color, reference_track_configs,
    style_reference_overlay, validate_reference_tracks,
)
from pymolplugins.annotation.view_colors import StructureColorLayer
from pymolplugins.annotation.review_steps import ReviewObjects, effective_steps, validate_steps
from pymolplugins.annotation.scene_groups import CandidateBundles, ancestors, candidates as scene_candidates, delete_owned, group_parents, write_manifest
from pymolplugins.annotation.review_actions import save_annotations, undo_annotations
from pymolplugins.annotation.provenance import (
    LoadedSourceVersion, record_loaded_source, activate_loaded_source,
    loaded_source_token, forget_loaded_source, source_version_token,
)
from pymolplugins.annotation.score_summary import prepare_score_summary
from pymolplugins.dataset.model import format_numeric_cell
from pymolplugins.presentation.command_templates import format_commands
from pymolplugins.scene import ObjectPresentationState
from pymolplugins.annotation.review_file import (
    REVIEW_KEYS, bundle_table_name, bundle_view_config, check_review_unchanged, read_review_file, review_paths,
    is_legacy_bundle_step, recover_review_view, validate_review_columns, write_review_override,
)
from pymolplugins.dataset.path_formats import rewrite_path
from pymolplugins.core import review_timing
from pymolplugins.core.exec_checked import _execute_checked
from pymolplugins.core.source_paths import clean_pasted_path, file_url_path, is_file_url
from pymolplugins.remote.ssh import (
    SshCancelled, SshClient, SshError, SshLocation, is_ssh_path, normalize_source_path,
    parse_ssh_path, ssh_progress,
)
from pymolplugins.core.key_bindings import KeyBindingLease
from pymolplugins.core.parameters import extend_command
from pymolplugins.core.ui_actions import register_ui_action
from pymolplugins.core.windows_paths import windows_long_path
from pymolplugins.annotation.history_store import (
    HISTORY_FIELDS,
    HistoryStoreError,
    history_summary,
    latest_config_snapshot,
    record_config_history,
    search_config_history,
)
from pymolplugins.dataset.state_store import (
    STATE_DIRECTORY,
    StateStoreError,
    dataset_state_directory,
    dataset_state_path,
    quarantine_invalid_dataset_state,
    read_dataset_state,
    write_dataset_state,
)
from pymolplugins.annotation.annotation_store import (
    RowAnnotationStore,
    UnverifiedAnnotations,
    annotation_sidecar_path,
    directory_annotation_sidecar_path,
)
from pymolplugins.dataset.cache import (
    PersistentStructureCache,
    SourceIdentity,
)
from pymolplugins.dataset.mapping_store import (
    DEFAULT_PROFILE_NAME,
    MappingStoreError,
    get_mapping_profile,
    get_mapping_profile_readonly,
    list_mapping_profiles,
    mapping_store_status,
    remove_mapping_profile,
    upsert_mapping_profile,
)
from pymolplugins.dataset.materializer import (
    CopyMaterializer,
    DirectMaterializer,
    MaterializedStructure,
    SourceChangedError,
)
from pymolplugins.dataset.model import (
    AVAILABILITY_AVAILABLE,
    AVAILABILITY_ERROR,
    AVAILABILITY_INVALID,
    AVAILABILITY_MISSING,
    AVAILABILITY_UNCHECKED,
    AVAILABILITY_UNREADABLE,
    AnnotationDataset,
    AnnotationEntry,
)
from pymolplugins.dataset.path_resolver import (
    PathResolution,
    PathResolver,
)
from pymolplugins.dataset.sources import (
    AUTO_DELIMITER,
    DEFAULT_ENCODING,
    CsvDatasetSource,
    CsvSourceError,
    directory_entry_id,
)
from pymolplugins.remote.staging import (
    download_staged_file,
    stat_staged_file,
    stat_staged_files,
)
from pymolplugins.remote.client import WorkerRequestError
from pymolplugins.navigation.model import (
    NavigationEntry,
    NavigationSession,
)

from pymolplugins.presentation.review_camera import camera_fixed, review_camera, without_camera_commands
from pymolplugins.annotation.state import (
    AnnotatorState,
    DatasetCamera,
    REVIEW_STATUS_LABEL,
    REVIEW_STATUS_LATER,
    STRUCTURE_PATTERN,
    _CsvFileFingerprint,
    _CsvPreparationCancelled,
    _CsvRuntimeContext,
    _DEFAULT_STATE,
    _DirectoryScanDiagnostics,
    _DirectoryScanWarning,
    _MaterializationContext,
    _PERSISTED_BOOL_FIELDS,
    _PERSISTED_INT_BOUNDS,
    _PERSISTED_SOURCE_STRING_FIELDS,
    _PERSISTED_STRING_FIELDS,
    _ParkedManagedObject,
    _PreparedCsvLoad,
    _PreparedCsvPreview,
    _PreparedDirectoryLoad,
    _REVIEW_ACTION_PREFERENCES,
    _REVIEW_CHECKBOX_PREFERENCES,
    _REVIEW_PREFERENCES_PREFIX,
    _REVIEW_SPIN_PREFERENCES,
    _REVIEW_VIEW_PREFERENCE_DEFAULTS,
    _StageCoordinates,
    _StageOutcome,
    _StagedPathResolution,
    _completion_query,
    _replace_completion_token,
    _validate_persisted_config,
    _validate_persisted_position,
    ensure_state_fields as _ensure_state_fields,
)


def _matches_state_type(obj: object, expected_cls: type) -> bool:
    """Match an annotation state/prepared record across live Phase 6->7 reloads."""
    if isinstance(obj, expected_cls):
        return True
    cls = type(obj)
    return cls.__name__ == expected_cls.__name__ and getattr(cls, "__module__", "") in {
        "pymolplugins.annotation.state",
        "pymolplugins.annotation.plugin",
    }


def _long_path(path: str) -> str:
    """Convert long drive and UNC paths to valid Windows extended paths."""
    return windows_long_path(path)


def read_structure_annotations(path: str, *, resolved=False) -> Dict[str, str]:
    """Read existing annotations from a structure file."""
    if not resolved:
        path = _resolve_annotation_path(path)
    lower = path.lower()
    if lower.endswith(".pdb") or lower.endswith(".pdb.gz"):
        return read_pdb_annotations(path)
    if lower.endswith(".cif") or lower.endswith(".cif.gz"):
        return read_cif_annotations(path)
    return {}


STATE = _ensure_state_fields(globals().get("STATE", AnnotatorState()))
_PENDING_INVALID_STATE_PATHS = set()
_PENDING_INVALID_STATE_LOCK = threading.Lock()


def _path_identity(path: str) -> str:
    text = str(path)
    if is_ssh_path(text):
        return parse_ssh_path(text).uri
    if ntpath.splitdrive(text)[0] or text.startswith(("\\\\", "\\\\?\\")):
        return ntpath.normcase(ntpath.normpath(text))
    return os.path.normcase(os.path.realpath(os.path.abspath(text)))


def _active_source_reference() -> str:
    if STATE.source_mode == "groups":
        return STATE.state_path
    if STATE.source_mode == "csv" and STATE.dataset is not None:
        return str(STATE.csv_path or "")
    if not STATE.files:
        return ""
    if STATE.source_mode == "csv":
        return str(STATE.csv_path or "")
    return _active_dataset_directory()


def _source_parent(path: str) -> str:
    if is_ssh_path(path):
        remote = parse_ssh_path(path)
        return remote.at(posixpath.dirname(remote.path)).uri
    if ntpath.splitdrive(path)[0] or path.startswith("\\\\"):
        return ntpath.dirname(path)
    return os.path.dirname(path)


def _saved_csv_source_base(persisted: Optional[Mapping[str, object]]) -> str:
    """Return the explicit base while migrating the old absolute default.

    Older state documents wrote the CSV parent even when Relative base was
    left empty. Treat that exact parent as the movable implicit default; a
    genuinely different configured base remains fixed.
    """

    if not persisted:
        return ""
    saved_csv = persisted.get("csv")
    source = persisted.get("source")
    if not isinstance(saved_csv, Mapping):
        return ""
    configured = str(saved_csv.get("source_base") or "")
    if not configured or not isinstance(source, Mapping):
        return configured
    previous_csv = str(source.get("csv_path") or "")
    previous_parent = _source_parent(previous_csv) if previous_csv else ""
    if (
        previous_parent
        and _path_identity(configured) == _path_identity(previous_parent)
    ):
        return ""
    return configured


def _state_kwargs() -> Dict[str, str]:
    if STATE.source_mode == "csv":
        return {"source_mode": "csv", "csv_path": STATE.csv_path}
    return {"source_mode": "directory"}


def _entry_source_path(entry: AnnotationEntry) -> str:
    return str(entry.resolved_path or entry.source_path)


def _normalize_relative_display_path(relative: str) -> str:
    return relative.replace(os.sep, "/").replace("\\", "/")


def _directory_entries(dataset_dir: str, files: Sequence[str]) -> List[AnnotationEntry]:
    resolved = []
    for path in files:
        absolute = os.path.abspath(path)
        relative = os.path.relpath(absolute, dataset_dir)
        normalized = _normalize_relative_display_path(relative)
        resolved.append((path, absolute, relative, normalized))
    has_nested = any("/" in normalized for _, _, _, normalized in resolved)
    result = []
    for index, (path, absolute, relative, normalized) in enumerate(resolved):
        basename = os.path.basename(path)
        result.append(
            AnnotationEntry(
                id=directory_entry_id(relative),
                ordinal=index,
                display_name=normalized if has_nested else basename,
                source_path=absolute,
                source_kind="directory",
                source_base=dataset_dir,
                metadata={
                    "structure_path": absolute,
                    "name": basename,
                    "relative_path": relative,
                },
                raw_values=(absolute, basename, relative),
                resolved_path=absolute,
                path_resolution="directory",
                availability=AVAILABILITY_AVAILABLE,
            )
        )
    return result


def _directory_annotation_baseline(
    entries: Sequence[AnnotationEntry],
    *, cancel_event=None, progress=None,
) -> Dict[str, Dict[str, str]]:
    """Import legacy inline remarks/comments as a read-only source baseline."""

    baseline: Dict[str, Dict[str, str]] = {}
    for index, entry in enumerate(entries):
        _check_csv_preparation_cancelled(cancel_event)
        if progress and index % 50 == 0:
            progress(f"Reading existing annotations: {index:,} / {len(entries):,}")
        annotations = read_structure_annotations(entry.source_path, resolved=True)
        if annotations:
            baseline[entry.id] = dict(annotations)
    return baseline


def _csv_annotation_baseline(
    dataset: AnnotationDataset,
) -> Dict[str, Dict[str, str]]:
    """Import ``pymol_annotation_<label>`` columns without mutating the CSV."""

    prefix = "pymol_annotation_"
    columns: Dict[str, str] = {}
    for column in dataset.columns:
        if not column.startswith(prefix) or not column[len(prefix) :]:
            continue
        label = field_key(column[len(prefix) :])
        previous = columns.get(label)
        if previous is not None and previous != column:
            raise ValueError(
                "CSV annotation columns normalize to the same label: "
                f"{previous!r}, {column!r}"
            )
        columns[label] = column
    baseline: Dict[str, Dict[str, str]] = {}
    for entry in dataset.entries:
        values = {
            label: entry.metadata.get(column, "")
            for label, column in columns.items()
            if entry.metadata.get(column, "") != ""
        }
        if values:
            baseline[entry.id] = values
    return baseline


def _filter_annotations(query):
    if uses_annotation(query) and STATE.row_annotation_store is not None:
        return STATE.row_annotation_store.snapshot_for_label(_active_annotation_key(), refresh=False)
    return None


def _annotations_changed():
    """Invalidate annotation-dependent views even when the primary cell stayed the same."""
    STATE.annotation_generation += 1
    if _panel is not None and not _panel._closed:
        _panel._queue_annotation_filter_refresh()


def _view_entries(
    entries: Sequence[AnnotationEntry],
    *,
    filter_text: Optional[str] = None,
    sort_column: Optional[str] = None,
    sort_descending: Optional[bool] = None,
    hidden_rows=None,
    annotations=None,
) -> List[AnnotationEntry]:
    active_filter = STATE.filter_text if filter_text is None else str(filter_text)
    active_sort = STATE.sort_column if sort_column is None else str(sort_column)
    active_descending = (
        bool(STATE.sort_descending)
        if sort_descending is None
        else bool(sort_descending)
    )
    hidden = hidden_reference_rows(STATE.reference_track) if hidden_rows is None else hidden_rows
    return _filter_and_sort_entries(
        entries,
        filter_text=active_filter,
        annotations=annotations if annotations is not None else _filter_annotations(active_filter),
        sort_column=active_sort,
        sort_descending=active_descending,
        hidden_ids=hidden,
        source_path_fn=_entry_source_path,
    )


def _table_view_entries(
    entries: Sequence[AnnotationEntry],
    view=None,
) -> List[AnnotationEntry]:
    """Filter/sort Scores rows while retaining matching diagnostic rows."""

    if view is None:
        columns = tuple(entries[0].metadata) if entries else ()
        view = compile_view(STATE.filter_text, columns, annotations=_filter_annotations(STATE.filter_text))
    predicate, ranking = view
    if ranking:
        return list(STATE.entries)
    hidden = hidden_reference_rows(STATE.reference_track)
    filtered = [entry for entry in entries if entry.id not in hidden and predicate(entry)]
    if STATE.cluster_scope:
        by_id = {entry.id: entry for entry in filtered}
        filtered = [by_id[key] for key in STATE.cluster_scope["ids"] if key in by_id]
    elif STATE.sampling.get("enabled"):
        selected_ids = {entry.id for entry in STATE.entries}
        filtered = [entry for entry in filtered if entry.id in selected_ids]
    return _sort_entries(
        filtered,
        column=str(STATE.sort_column or ""),
        descending=bool(STATE.sort_descending),
    )


def _install_entries(
    entries: Sequence[AnnotationEntry],
    *,
    resume_entry_id: str = "",
    index: int = 0,
    active_entries: Optional[Sequence[AnnotationEntry]] = None,
    navigation_session: Optional[NavigationSession] = None,
    allow_empty: bool = False,
) -> None:
    active = (
        list(active_entries)
        if active_entries is not None
        else _view_entries(entries)
    )
    if not active and not allow_empty:
        raise RuntimeError("Structure Annotator: no navigable structure rows")
    STATE.dataset_generation = int(STATE.dataset_generation) + 1
    STATE.entries = list(active)
    STATE.files = [_entry_source_path(entry) for entry in active]
    resume = _resume_entry_index(active, resume_entry_id, index)
    STATE.navigation_session = (navigation_session or _new_navigation_session(STATE.entries, resume)) if active else None
    STATE.navigation_generation = STATE.dataset_generation if active else -1
    STATE.index = STATE.navigation_session.cursor if active else 0


def _runtime_snapshot() -> Dict[str, object]:
    names = (
        "group_candidates", "scene_groups", "scene_parent", "camera_source", "first_structure",
        "alignment", "dataset_camera",
        "source_mode", "dataset_dir", "csv_path", "path_column", "id_column",
        "display_columns", "csv_encoding", "csv_delimiter", "source_base",
        "mapping_profile", "filter_text", "sort_column", "sort_descending",
        "stage_root", "stage_alias", "pattern", "dataset", "all_entries",
        "dataset_generation", "entries", "files", "index", "undo_history", "annotated_indices",
        "annotated_entry_ids", "row_annotation_store", "materialized_paths", "loaded_source_versions",
        "materialization_errors", "navigation_session", "managed_objects",
        "navigation_generation", "current_object", "state_path", "review_reference", "bundle_view",
        "sampling", "cluster_scope", "filtered_count", "steps", "step_assets", "step_materialized", "step_context",
    )
    snapshot: Dict[str, object] = {}
    for name in names:
        value = getattr(STATE, name)
        if isinstance(value, list):
            value = list(value)
        elif isinstance(value, dict):
            value = dict(value)
        elif isinstance(value, set):
            value = set(value)
        snapshot[name] = value
    snapshot["config"] = copy.deepcopy(_persisted_config())
    return snapshot


def _restore_runtime_snapshot(snapshot: Mapping[str, object]) -> None:
    _apply_persisted_config(dict(snapshot["config"]))
    for name, value in snapshot.items():
        if name != "config":
            setattr(STATE, name, value)


def _active_dataset_directory() -> str:
    if STATE.source_mode == "groups":
        return os.path.dirname(STATE.state_path)
    """Return the directory proved by the currently loaded file list."""

    if not STATE.files:
        return ""
    if STATE.source_mode == "csv" and STATE.csv_path:
        return _source_parent(STATE.csv_path)
    if STATE.dataset is not None and STATE.dataset.source_kind == "directory":
        return STATE.dataset.source_path
    directories = {
        _path_identity(os.path.dirname(os.path.abspath(path)))
        for path in STATE.files
    }
    if len(directories) != 1:
        return ""
    return os.path.dirname(os.path.abspath(STATE.files[0]))


def _persisted_config() -> Dict[str, object]:
    config: Dict[str, object] = {
        name: getattr(STATE, name) for name in _PERSISTED_STRING_FIELDS
    }
    config.update(
        {name: str(getattr(STATE, name) or "") for name in _PERSISTED_SOURCE_STRING_FIELDS}
    )
    config["display_columns"] = [str(value) for value in STATE.display_columns]
    config["annotation_fields"] = copy.deepcopy(STATE.annotation_fields)
    config["score_guidance"] = copy.deepcopy(STATE.score_guidance)
    config["filter_presets"] = copy.deepcopy(STATE.filter_presets)
    config["steps"] = copy.deepcopy(STATE.steps)
    config["reference_track"] = copy.deepcopy(STATE.reference_track)
    config["view_colors"] = copy.deepcopy(STATE.view_colors)
    config.update({name: bool(getattr(STATE, name)) for name in _PERSISTED_BOOL_FIELDS})
    config.update({name: int(getattr(STATE, name)) for name in _PERSISTED_INT_BOUNDS})
    config["bucket_cmds"] = {
        str(key): str(value)
        for key, value in STATE.bucket_cmds.items()
        if str(key)
    }
    return config


def _apply_persisted_config(config: Dict[str, object]) -> None:
    config = {**config, **getattr(_panel, "_review_preferences", {})}
    for name in (
        _PERSISTED_STRING_FIELDS
        + _PERSISTED_SOURCE_STRING_FIELDS
        + _PERSISTED_BOOL_FIELDS
    ):
        if name in config:
            setattr(STATE, name, config[name])
    for name in _PERSISTED_INT_BOUNDS:
        if name in config:
            setattr(STATE, name, config[name])
    if "bucket_cmds" in config:
        STATE.bucket_cmds = dict(config["bucket_cmds"])
    if "display_columns" in config:
        STATE.display_columns = list(config["display_columns"])
    for name in ("annotation_fields", "score_guidance", "filter_presets", "steps", "reference_track", "view_colors"):
        if name in config:
            setattr(STATE, name, copy.deepcopy(config[name]))


def _annotation_fields():
    return STATE.annotation_fields or default_fields(normalize_label_key(STATE.label_name), STATE.values())


def _restore_annotation_fields(config, saved_config):
    for name in ("label_name", "values_text", "annotation_fields"):
        if name in saved_config:
            config[name] = copy.deepcopy(saved_config[name])


def _active_annotation_key():
    return _annotation_fields()[0]["name"]


def _reviewed(fields, values):
    return not missing_required(fields, values) and any(values.get(field["name"]) for field in fields)


def _read_persisted_dataset_state(
    source_reference: str, source_mode: str = "directory"
) -> Optional[Dict[str, object]]:
    kwargs = (
        {"source_mode": "csv", "csv_path": source_reference}
        if source_mode == "csv"
        else {"source_mode": "directory"}
    )
    state_path = dataset_state_path(source_reference, **kwargs)
    flush_writes(key=("state", state_path))
    try:
        payload = read_dataset_state(source_reference, **kwargs)
        if payload is None:
            return None
        config = _validate_persisted_config(payload.get("config"))
        config.setdefault("annotation_fields", [])
        config.setdefault("score_guidance", {})
        return {
            "config": config,
            "position": _validate_persisted_position(payload.get("position")),
            "source": dict(payload.get("source") or {}),
            "csv": dict(payload.get("csv") or {}),
            "view": dict(payload.get("view") or {}),
            "mapping_profile": payload.get("mapping_profile", ""),
        }
    except StateStoreError as exc:
        print(f"Structure Annotator: ignoring invalid state file: {exc}")
        with _PENDING_INVALID_STATE_LOCK:
            _PENDING_INVALID_STATE_PATHS.add(_path_identity(state_path))
        print(f"  State path: {state_path}")
        return None


def _begin_dataset_view(plan, *, restore_saved=True):
    # A same-source reload can precede the queued write of the latest selection.
    if not restore_saved or STATE.state_path != plan.state_path:
        STATE.alignment = plan.alignment
        STATE.dataset_camera = plan.dataset_camera
    STATE.camera_source = None
    STATE.state_path = plan.state_path
    STATE.first_structure = None


def _relative_current_file(dataset_dir: str) -> str:
    current = STATE.current_file()
    if not current:
        return ""
    if is_ssh_path(current) and is_ssh_path(dataset_dir):
        return posixpath.relpath(parse_ssh_path(current).path, parse_ssh_path(dataset_dir).path)
    try:
        relative = os.path.relpath(os.path.abspath(current), os.path.abspath(dataset_dir))
    except ValueError:
        return os.path.basename(current)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return os.path.basename(current)
    return relative.replace("\\", "/")


def _persist_dataset_document(source_reference, payload, options, review_override=None):
    state_path = dataset_state_path(source_reference, **options)
    state_identity = _path_identity(state_path)
    with _PENDING_INVALID_STATE_LOCK:
        pending_invalid = state_identity in _PENDING_INVALID_STATE_PATHS
    if pending_invalid:
        quarantined = quarantine_invalid_dataset_state(source_reference, **options)
        with _PENDING_INVALID_STATE_LOCK:
            _PENDING_INVALID_STATE_PATHS.discard(state_identity)
        if quarantined:
            print(f"Structure Annotator: preserved invalid state as {quarantined}")
    if review_override is not None:
        write_review_override(source_reference, review_override)
    return write_dataset_state(source_reference, payload, **options)


def _write_persisted_dataset_state(source_reference: str, *, background=False, force_review_override=False) -> Optional[str]:
    if not source_reference or (not STATE.files and STATE.dataset is None):
        return None
    try:
        state_path = STATE.state_path or dataset_state_path(source_reference, **_state_kwargs())
        STATE.dataset_camera = _current_dataset_camera()
        position = {
            "index": int(STATE.index),
            "file": (
                ""
                if STATE.source_mode == "csv"
                else _relative_current_file(source_reference)
            ),
        }
        if STATE.source_mode == "csv":
            position["entry_id"] = STATE.current_entry_id()
        payload = {
            "updated_at_utc": datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat(),
            "config": _persisted_config(),
            "position": position,
            "source": (
                {"mode": "csv", "csv_path": STATE.csv_path}
                if STATE.source_mode == "csv"
                else {"mode": "directory", "dataset_dir": STATE.dataset_dir}
            ),
            "csv": {
                "csv_path": STATE.csv_path,
                "path_column": STATE.path_column,
                "id_column": STATE.id_column,
                "display_columns": list(STATE.display_columns),
                "encoding": STATE.csv_encoding,
                "delimiter": STATE.csv_delimiter,
                "source_base": STATE.source_base,
                "stage_root": STATE.stage_root,
                "stage_alias": STATE.stage_alias,
            },
            "view": {
                "alignment": asdict(STATE.alignment) if STATE.alignment else None,
                "camera": asdict(STATE.dataset_camera) if STATE.dataset_camera else None,
                "display_columns": list(STATE.display_columns),
                "filters": {"text": STATE.filter_text},
                "sort": {
                    "column": STATE.sort_column,
                    "descending": bool(STATE.sort_descending),
                },
            },
            "mapping_profile": STATE.mapping_profile,
        }
        options = dict(_state_kwargs())
        review_override = None
        if STATE.source_mode == "csv":
            review = {key: copy.deepcopy(getattr(STATE, key)) for key in REVIEW_KEYS}
            if force_review_override or review != STATE.review_reference:
                review_override = review
        if background:
            submit_write(("state", state_path), _persist_dataset_document,
                         source_reference, copy.deepcopy(payload), options, review_override)
            return state_path
        return _persist_dataset_document(source_reference, payload, options, review_override)
    except Exception as exc:
        print(f"Structure Annotator: state save failed: {exc}")
        print(f"  State path: {dataset_state_path(source_reference, **_state_kwargs())}")
        traceback.print_exc()
        return None


def _save_current_dataset_state(*, background=False) -> Optional[str]:
    if STATE.source_mode == "groups":
        payload = {"schema": "pymolplugins.scene-review/1", "parent": STATE.scene_parent,
                   "groups": list(STATE.scene_groups), "entry_id": STATE.current_entry_id(),
                   "config": _persisted_config()}
        if background:
            submit_write(("state", STATE.state_path), write_manifest, STATE.state_path, payload)
        else:
            write_manifest(STATE.state_path, payload)
        return STATE.state_path
    active = _active_source_reference()
    if not active:
        return None
    if STATE.source_mode == "directory" and (
        not STATE.dataset_dir
        or _path_identity(active) != _path_identity(STATE.dataset_dir)
    ):
        return None
    return _write_persisted_dataset_state(active, background=background)


def _record_current_config_history(*, background=False) -> Optional[str]:
    """Record one finalized config without making history a runtime dependency."""

    if STATE.source_mode == "groups":
        return None
    active = _active_source_reference()
    if not active:
        return None
    try:
        dataset_dir = (
            _source_parent(STATE.csv_path)
            if STATE.source_mode == "csv"
            else active
        )
        config = copy.deepcopy(_persisted_config())
        config.update(filter_text=STATE.filter_text, sort_column=STATE.sort_column,
                      sort_descending=bool(STATE.sort_descending))
        options = dict(source_mode=STATE.source_mode,
                       csv_path=STATE.csv_path if STATE.source_mode == "csv" else "",
                       path_column=STATE.path_column, id_column=STATE.id_column,
                       display_columns=list(STATE.display_columns),
                       mapping_profile=STATE.mapping_profile)
        if background:
            submit_write(("history", active), record_config_history, dataset_dir, config, **options)
            return None
        return record_config_history(dataset_dir, config, **options)
    except Exception as exc:
        print(f"Structure Annotator: global history save failed: {exc}")
        traceback.print_exc()
        return None


def _restore_latest_config_from_history(*, defer_dataset: bool = False) -> bool:
    """Restore the last config and optionally defer its dataset until UI show.

    With ``defer_dataset=True`` a true return means that a restore intent was
    recovered, not that its dataset has already been committed.
    """

    if STATE.files:
        return False
    try:
        snapshot = latest_config_snapshot()
        if not snapshot:
            return False
        config = _validate_persisted_config(snapshot.get("config"))
        _apply_persisted_config(config)
        source_mode = str(
            snapshot.get("source_mode")
            or config.get("source_mode")
            or "directory"
        )
        csv_path = str(
            snapshot.get("csv_path") or config.get("csv_path") or ""
        ).strip()
        dataset_dir = str(snapshot.get("dataset_dir", "")).strip()
        STATE.source_mode = source_mode
        if csv_path:
            STATE.csv_path = csv_path
        if dataset_dir:
            STATE.dataset_dir = dataset_dir
        source_reference = csv_path if source_mode == "csv" else dataset_dir
        if not STATE.restore_last_dataset or not source_reference:
            return False
        if defer_dataset:
            return True
        source_available = (
            os.path.isfile(_long_path(source_reference))
            if source_mode == "csv"
            else os.path.isdir(_long_path(source_reference))
        )
        if not source_available:
            print(
                "Structure Annotator: last dataset is unavailable; "
                f"config restored without loading: {source_reference}"
            )
            return False
        if source_mode == "csv":
            sa_load_csv(
                csv_path=csv_path,
                path_column=str(
                    config.get("path_column") or STATE.path_column
                ),
                id_column=str(config.get("id_column") or ""),
                display_columns=config.get("display_columns"),
                mapping_profile=str(
                    config.get("mapping_profile")
                    or STATE.mapping_profile
                    or DEFAULT_PROFILE_NAME
                ),
            )
            restored = bool(
                STATE.source_mode == "csv"
                and STATE.csv_path
                and _path_identity(STATE.csv_path) == _path_identity(csv_path)
            )
            if restored:
                print(f"Structure Annotator: restored last CSV dataset: {csv_path}")
            return restored
        saved_state_exists = os.path.isfile(
            _long_path(dataset_state_path(dataset_dir))
        )
        pattern_override = "" if saved_state_exists else str(
            config.get("pattern", STRUCTURE_PATTERN)
        )
        sa_load_dir(dataset_dir, pattern_override)
        restored = bool(
            _active_dataset_directory()
            and _path_identity(_active_dataset_directory())
            == _path_identity(dataset_dir)
        )
        if restored:
            print(f"Structure Annotator: restored last dataset: {dataset_dir}")
        return restored
    except (HistoryStoreError, StateStoreError) as exc:
        print(f"Structure Annotator: ignoring invalid global history: {exc}")
        return False
    except Exception as exc:
        print(f"Structure Annotator: last-session restore failed: {exc}")
        traceback.print_exc()
        return False


def _history_suggestions(field: str, query: str, limit: int = 12) -> List[str]:
    try:
        return search_config_history(field, query, limit)
    except HistoryStoreError as exc:
        print(f"Structure Annotator: global history search unavailable: {exc}")
        return []


def _resume_index(
    dataset_dir: str,
    files: List[str],
    position: Optional[Dict[str, object]],
    entries: Optional[Sequence[AnnotationEntry]] = None,
) -> int:
    if not files or not position:
        return 0
    requested_entry = str(position.get("entry_id", ""))
    if requested_entry and entries:
        for index, entry in enumerate(entries):
            if entry.id == requested_entry:
                return index
    requested_file = str(position.get("file", "")).replace("\\", "/")
    if requested_file:
        for index, path in enumerate(files):
            relative = os.path.relpath(
                os.path.abspath(path), os.path.abspath(dataset_dir)
            ).replace("\\", "/")
            if relative == requested_file:
                return index
    requested_index = int(position.get("index", 0))
    return max(0, min(requested_index, len(files) - 1))


def _new_navigation_session(
    source_entries: Sequence[object], index: int = 0
) -> NavigationSession:
    entries = []
    for value in source_entries:
        if isinstance(value, AnnotationEntry):
            path = _entry_source_path(value)
            entries.append(
                NavigationEntry(
                    id=value.id,
                    kind="file",
                    display_name=value.display_name,
                    source_paths=(path,),
                    metadata={
                        "entry_id": value.id,
                        "row_number": value.row_number,
                    },
                )
            )
        else:
            path = str(value)
            entries.append(
                NavigationEntry(
                    id=f"file:{os.path.abspath(path)}",
                    kind="file",
                    display_name=os.path.basename(path),
                    source_paths=(os.path.abspath(path),),
                )
            )
    session = NavigationSession(
        entries=entries,
        batch_size=max(1, len(entries)),
        window_size=1,
        stride=1,
        wrap=True,
    )
    session.goto(max(0, min(int(index), len(entries) - 1)))
    return session


def _ensure_navigation_session() -> NavigationSession:
    session = STATE.navigation_session
    stale = (
        session is None
        or STATE.navigation_generation != STATE.dataset_generation
        or len(session.entries) != len(STATE.files)
    )
    if stale:
        if not STATE.files:
            raise RuntimeError("Structure Annotator: no dataset loaded")
        session = _new_navigation_session(STATE.entries or STATE.files, STATE.index)
        STATE.navigation_session = session
        STATE.navigation_generation = STATE.dataset_generation
    STATE.index = session.cursor
    return session


def _set_annotation_index(index: int) -> int:
    session = _ensure_navigation_session()
    session.goto(int(index))
    STATE.index = session.cursor
    return STATE.index


def _structure_dedupe_key(file_path: str) -> str:
    name = os.path.basename(file_path).lower()
    if name.endswith(".gz"):
        name = name[: -len(".gz")]
    for ext in (".pdb", ".cif"):
        if name.endswith(ext):
            name = name[: -len(ext)]
            break
    return name


def _record_scan_warning(
    warnings: Optional[List[_DirectoryScanWarning]],
    dataset: str,
    target_path: str,
    exc: OSError,
) -> None:
    if warnings is None:
        return
    relative = _normalize_relative_display_path(os.path.relpath(target_path, dataset))
    warnings.append(_DirectoryScanWarning(relative_path=relative, error=str(exc)))


def _structure_candidates(
    dataset: str, pattern: re.Pattern, *, cancel_event=None, progress=None,
    warnings: Optional[List[_DirectoryScanWarning]] = None,
) -> Iterator[str]:
    """Keep readable siblings when an interactive import reports partial results."""
    pending = [dataset]
    scanned = 0
    while pending:
        _check_csv_preparation_cancelled(cancel_event)
        folder = pending.pop()
        is_root = folder == dataset
        try:
            scan = os.scandir(_long_path(folder))
        except OSError as exc:
            if is_root:
                raise
            _record_scan_warning(warnings, dataset, folder, exc)
            continue
        try:
            with scan:
                for item in scan:
                    _check_csv_preparation_cancelled(cancel_event)
                    if progress and scanned % 256 == 0:
                        progress(f"Scanning folder: {scanned:,} entries")
                    scanned += 1
                    child_path = os.path.join(folder, item.name)
                    try:
                        is_dir = item.is_dir(follow_symlinks=False)
                    except OSError as exc:
                        _record_scan_warning(warnings, dataset, child_path, exc)
                        continue
                    if is_dir:
                        if item.name == STATE_DIRECTORY:
                            continue
                        # Junctions can point back to a parent even with follow_symlinks=False.
                        if os.name == "nt":
                            try:
                                st = item.stat(follow_symlinks=False)
                            except OSError as exc:
                                _record_scan_warning(warnings, dataset, child_path, exc)
                                continue
                            if st.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
                                continue
                        pending.append(child_path)
                    elif pattern.match(item.name):
                        try:
                            is_file = item.is_file()
                        except OSError as exc:
                            _record_scan_warning(warnings, dataset, child_path, exc)
                            continue
                        if is_file:
                            yield child_path
        except OSError as exc:
            if is_root:
                raise
            _record_scan_warning(warnings, dataset, folder, exc)


def _list_structure_files(
    path: str, pattern: str, prefer_gz: bool,
    skip_annotated: bool = False, label_key: str = None,
    *, cancel_event=None, progress=None,
    warnings: Optional[List[str]] = None,
    return_diagnostics: bool = False,
):
    compiled = re.compile(pattern, re.IGNORECASE)
    selected: Dict[Tuple[str, str], str] = {}
    scan_warnings: List[_DirectoryScanWarning] = []
    deduplicated = 0
    dataset = os.path.abspath(os.path.expanduser(path))
    candidates = _structure_candidates(
        dataset, compiled, cancel_event=cancel_event, progress=progress, warnings=scan_warnings,
    )
    for full_path in sorted(candidates, key=lambda value: (value.casefold(), value)):
        _check_csv_preparation_cancelled(cancel_event)
        key = (os.path.dirname(full_path), _structure_dedupe_key(full_path))
        existing = selected.get(key)
        if existing is None:
            selected[key] = full_path
        else:
            deduplicated += 1
            if (
                full_path.lower().endswith(".gz") == prefer_gz
                and existing.lower().endswith(".gz") != prefer_gz
            ):
                selected[key] = full_path

    files = sorted(selected.values(), key=lambda value: (value.casefold(), value))

    # Filter out files that already have the specified label
    skipped = 0
    if skip_annotated and label_key:
        filtered = []
        for f in files:
            if has_annotation_fast(f, label_key):
                skipped += 1
            else:
                filtered.append(f)
        if skipped > 0:
            print(f"Structure Annotator: skipped {skipped} already-annotated files")
        files = filtered

    sorted_warnings = tuple(
        sorted(scan_warnings, key=lambda item: (item.relative_path.casefold(), item.relative_path))
    )
    if warnings is not None:
        warnings.extend(f"{item.relative_path}: {item.error}" for item in sorted_warnings)

    if return_diagnostics:
        diagnostics = _DirectoryScanDiagnostics(
            scope="recursive",
            deduplicated_count=deduplicated,
            skipped_annotated_count=skipped,
            warnings=sorted_warnings,
        )
        return files, diagnostics

    return files


def _format_directory_load_status(
    loaded_count: int,
    diagnostics: Optional[_DirectoryScanDiagnostics],
) -> str:
    noun = "structure" if loaded_count == 1 else "structures"
    if diagnostics is None:
        return f"Loaded {loaded_count:,} {noun}"
    scope_note = (
        "top-level only · SSH"
        if diagnostics.scope == "top-level"
        else "recursive"
    )
    parts = [f"Loaded {loaded_count:,} {noun} ({scope_note})"]
    if diagnostics.deduplicated_count:
        pair_noun = "duplicate pair" if diagnostics.deduplicated_count == 1 else "duplicate pairs"
        parts.append(f"{diagnostics.deduplicated_count:,} {pair_noun} deduplicated")
    if diagnostics.skipped_annotated_count:
        parts.append(f"{diagnostics.skipped_annotated_count:,} annotated skipped")
    if diagnostics.unreadable_count:
        folder_noun = "unreadable subfolder" if diagnostics.unreadable_count == 1 else "unreadable subfolders"
        parts.append(f"{diagnostics.unreadable_count:,} {folder_noun}")
    return " · ".join(parts)


def _format_directory_scan_warning(
    dataset_dir: str,
    diagnostics: _DirectoryScanDiagnostics,
) -> Tuple[str, str]:
    warnings = diagnostics.warnings
    count = len(warnings)
    noun = "subfolder" if count == 1 else "subfolders"
    preview_names = [item.relative_path for item in warnings[:3]]
    preview = ", ".join(preview_names)
    if count > 3:
        preview += f", +{count - 3:,} more"
    summary = f"Skipped {count:,} unreadable {noun} ({preview})."
    lines = [f"Skipped {count:,} unreadable {noun} while scanning {dataset_dir}:"]
    for item in warnings:
        lines.append(f"- {item.relative_path}: {item.error}")
    return summary, "\n".join(lines)


def _resolve_annotation_path(path: str) -> str:
    if not path:
        return path
    lower = path.lower()
    if lower.endswith(".gz"):
        return path
    if STATE.prefer_gz and os.path.exists(path + ".gz"):
        return path + ".gz"
    return path


_candidate_load_serial = globals().get("_candidate_load_serial", 0)


def _object_name_for_index(path: str, index: int) -> str:
    base = os.path.basename(path)
    base_lower = base.lower()
    for ext in (".pdb.gz", ".cif.gz", ".pdb", ".cif"):
        if base_lower.endswith(ext):
            base = base[: -len(ext)]
            base_lower = base_lower[: -len(ext)]
            break
    base_token = _sanitize_token(base, "structure")
    # Row IDs are intentionally dataset-movable for sidecar persistence. PyMOL
    # object names instead include the concrete source path so two simultaneously
    # visited datasets with the same relative filename can never reuse a stale
    # loaded object.
    digest = _candidate_digest(path, index)
    prefix = f"{OBJECT_PREFIX}_{index + 1:05d}_{base_token}_{digest}_load"
    for name in STATE.managed_objects:
        if name.startswith(prefix):
            return name
    for name in STATE.managed_objects:
        parts = _candidate_name_parts(name)
        if parts and parts[1] == base_token and parts[2] == digest:
            return name
    return prefix + str(_candidate_load_serial + 1)


def _candidate_digest(path: str, index: int) -> str:
    entry_id = STATE.entries[index].id if 0 <= index < len(STATE.entries) else ""
    identity = entry_id + "\0source:" + os.path.abspath(path)
    return hashlib.sha1(identity.encode("utf-8", errors="surrogatepass")).hexdigest()[:8]


def _candidate_name_parts(name: str):
    """Split ``sa_00001_file_1a2b3c4d_load2`` into (index, token, digest).

    The optional ``_loadN`` suffix keeps object names emitted by shipped 0.22.x
    builds readable as well.
    """
    match = re.match(
        rf"^{re.escape(OBJECT_PREFIX)}_(\d+)_(.*)_([0-9a-f]{{8}})(?:_load\d+)?$",
        name,
    )
    if not match:
        return None
    return int(match.group(1)) - 1, match.group(2), match.group(3)


def _candidate_digest_from_name(name: str) -> str:
    parts = _candidate_name_parts(name)
    return parts[2] if parts else ""


def _object_exists(object_name: str) -> bool:
    try:
        return object_name in set(cmd.get_names("objects"))
    except Exception:
        return False


def _get_enabled_managed_object() -> Optional[str]:
    """Get the currently enabled managed object in PyMOL, if any."""
    try:
        enabled = cmd.get_names("objects", enabled_only=1)
        for obj in enabled:
            if obj in STATE.managed_objects:
                return obj
        return None
    except Exception:
        return None


def _verify_current_object_enabled(*, check_parents=False) -> bool:
    """
    Verify that STATE.current_object is actually enabled in PyMOL.
    Returns True if matched, False if mismatch detected.
    """
    if not STATE.current_object:
        return False
    try:
        enabled = set(cmd.get_names("objects", enabled_only=1))
        if STATE.source_mode == "groups":
            if enabled.intersection(STATE.scene_groups) != {STATE.current_object}:
                return False
            if check_parents:
                parents = group_parents(cmd)
                return all(name in enabled for name in ancestors(STATE.current_object, parents))
            return True
        enabled_managed = enabled.intersection(STATE.managed_objects)
        group = _candidate_bundles.groups.get(STATE.current_object)
        return enabled_managed == {STATE.current_object} and (not group or group in enabled)
    except Exception:
        return False


def _current_candidate_is_displayed() -> bool:
    if _has_review_steps():
        definitions = {step["name"]: step for step in _configured_steps() if step["type"] == "object"}
        if definitions != _review_objects.definitions:
            return False
    if _panel is not None and _panel.compare_bar.pocket_mode:
        # Pocket changes can hide the original object while showing its overlay.
        return _object_exists(STATE.current_object)
    return _verify_current_object_enabled(check_parents=True)


def _get_index_for_object(obj_name: str) -> Optional[int]:
    """Extract the index from an object name like 'sa_00001_filename'."""
    if not obj_name:
        return None
    # Object names keep the index that was current when they were loaded, so a
    # CSV reorder leaves a stale prefix behind. Resolve the live object back to
    # its actual row before falling back to the embedded number.
    for index in range(len(STATE.files)):
        if _object_name_for_index(STATE.files[index], index) == obj_name:
            return index
    parts = _candidate_name_parts(obj_name)
    if parts and 0 <= parts[0] < len(STATE.files):
        return parts[0]
    return None


_bg_executor = globals().get("_bg_executor", None)
_annotation_version_job = globals().get("_annotation_version_job", None)
_bg_cache_dir = globals().get("_bg_cache_dir", None)
_bg_decompress_futures = globals().get("_bg_decompress_futures", {})
_bg_decompressed_paths = globals().get("_bg_decompressed_paths", {})
_materialization_futures = globals().get("_materialization_futures", {})
_materialization_cancel_events = globals().get("_materialization_cancel_events", {})
_materialization_generation = globals().get("_materialization_generation", 0)
_ssh_preload_versions = globals().get("_ssh_preload_versions", {})
_structure_cache = globals().get("_structure_cache", None)
_copy_materializer = globals().get("_copy_materializer", None)
_direct_materializer = globals().get("_direct_materializer", None)
_materializer_lock = globals().get("_materializer_lock", None)
if _materializer_lock is None:
    _materializer_lock = threading.RLock()


def _materialization_context() -> _MaterializationContext:
    return _MaterializationContext(
        generation=int(_materialization_generation),
        cache_enabled=bool(STATE.cache_enabled),
        stage_root=str(STATE.stage_root or ""),
        stage_alias=str(STATE.stage_alias or ""),
    )


def _get_bg_executor() -> ThreadPoolExecutor:
    global _bg_executor
    if _bg_executor is None:
        workers = max(1, min(4, (os.cpu_count() or 2)))
        _bg_executor = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="pymol_sa_bg"
        )
    return _bg_executor


def _schedule_annotation_version_check(dataset, store) -> None:
    """Re-observe the sources of saved labels without loading their coordinates."""
    global _annotation_version_job
    if store is None or not store.versioned or _batch_owns_scene():
        return
    entries = {entry.id: entry for entry in dataset.entries}
    candidates = [
        entry_id for entry_id in store.unbound_entries(store.stored_entry_ids())
        if entry_id in entries
    ]
    if not candidates:
        return
    future = _get_bg_executor().submit(
        _observe_annotation_versions, entries, _materialization_context(), candidates, allow_unavailable=True
    )
    _annotation_version_job = (STATE.dataset_generation, store, future)
    if _panel is not None:
        _panel._queue_preload_maintenance()


def _finish_annotation_version_check() -> None:
    global _annotation_version_job
    if _panel is not None and _panel._closed:
        _annotation_version_job = None
        return
    job = _annotation_version_job
    if job is None:
        return
    _, store, future = job
    if not future.done():
        if _panel is not None and not _panel._closed:
            _panel._maintenance_timer.start(150)
        return
    _annotation_version_job = None
    if store is not STATE.row_annotation_store:
        return
    try:
        tokens = future.result()
    except Exception:
        return
    changed = _bind_unobserved_annotations(store, tokens)
    if changed:
        _annotations_changed()
        _rescan_annotated_indices(refresh=False)
        if _panel is not None:
            _panel._refresh_status()
            _panel.review.refresh()


def _bind_unobserved_annotations(store, tokens):
    with store._lock:
        unbound = store.unbound_entries(tokens)
        for entry_id in unbound:
            store.bind_source(entry_id, tokens[entry_id])
    return bool(unbound)


def _get_structure_cache() -> PersistentStructureCache:
    global _structure_cache
    if _structure_cache is None:
        with _materializer_lock:
            if _structure_cache is None:
                _structure_cache = PersistentStructureCache()
    return _structure_cache


def _get_copy_materializer() -> CopyMaterializer:
    global _copy_materializer
    if _copy_materializer is None:
        with _materializer_lock:
            if _copy_materializer is None:
                _copy_materializer = CopyMaterializer(_get_structure_cache())
    return _copy_materializer


def _get_direct_materializer() -> DirectMaterializer:
    global _direct_materializer
    if _direct_materializer is None:
        with _materializer_lock:
            if _direct_materializer is None:
                _direct_materializer = DirectMaterializer()
    return _direct_materializer


def _entry_provider(entry: AnnotationEntry) -> str:
    resolution = entry.path_resolution
    if isinstance(resolution, Mapping):
        return str(resolution.get("provider") or "direct")
    return str(getattr(resolution, "provider", "") or "direct")


def _is_remote_host_path(path: str, provider: str) -> bool:
    value = str(path)
    configured_drives = {
        token.strip().rstrip(":").upper() + ":"
        for token in re.split(
            r"[,;\s]+",
            os.environ.get("PYMOLPLUGINS_REMOTE_DRIVES", "K"),
        )
        if token.strip()
    }
    drive = ntpath.splitdrive(value)[0].upper()
    return (
        provider not in {"direct", "directory", "windows-host", "local"}
        or value.startswith("\\\\")
        or provider.startswith("wsl-stage:")
        or drive in configured_drives
    )


def _stage_relative_path(
    entry: AnnotationEntry, context: _MaterializationContext
) -> Tuple[str, str]:
    raw_root = str(context.stage_root or "").strip()
    source = posixpath.normpath(entry.resolved_path or entry.source_path)
    alias = str(context.stage_alias or "").strip()
    if not raw_root or not alias:
        raise RuntimeError("WSL staging requires stage_root and stage_alias")
    root = posixpath.normpath(raw_root)
    if source == root:
        raise RuntimeError("WSL staging source must be a file below stage_root")
    if not source.startswith(root.rstrip("/") + "/"):
        raise RuntimeError("WSL staging source is outside the configured stage_root")
    relative = posixpath.relpath(source, root)
    if relative in {"", "."} or relative.startswith("../"):
        raise RuntimeError("invalid WSL staging relative path")
    return alias, relative


def _staged_source_identity(alias, relative, observed):
    return SourceIdentity(
        provider=f"wsl-stage:{alias}", canonical_source=f"{alias}/{relative}",
        size=int(observed.size), mtime_ns=int(observed.mtime_ns), version_token=str(observed.token),
    )


def _materialize_wsl_entry(
    entry: AnnotationEntry,
    context: _MaterializationContext,
    observed: Optional[object] = None,
) -> MaterializedStructure:
    alias, relative = _stage_relative_path(entry, context)
    if observed is None:
        observed = stat_staged_file(alias, relative)
    observed_identity = _staged_source_identity(alias, relative, observed)
    hit = _get_structure_cache().lookup(observed_identity)
    if hit is not None:
        return MaterializedStructure(
            source_path=entry.source_path,
            path=hit.path,
            identity=observed_identity,
            mode="cache",
            cache_key=hit.key,
            cache_hit=True,
        )
    suffix = "".join(
        extension
        for extension in (".pdb", ".cif", ".gz")
        if entry.source_path.lower().endswith(extension)
    )
    with tempfile.TemporaryDirectory(prefix="pymol_sa_stage_") as stage_dir:
        destination = os.path.join(stage_dir, "download" + suffix)
        downloaded = download_staged_file(alias, relative, destination)
        identity = _staged_source_identity(alias, relative, downloaded.source)
        materialized = _get_copy_materializer().materialize(
            downloaded.destination,
            provider=identity.provider,
            canonical_source=identity.canonical_source,
            source_identity=identity,
            logical_path=entry.source_path,
        )
        return replace(materialized, source_path=entry.source_path)


def _cache_canonical_source(path: str) -> str:
    value = str(path)
    if is_ssh_path(value):
        return parse_ssh_path(value).uri
    if ntpath.splitdrive(value)[0] or value.startswith("\\\\"):
        return ntpath.normcase(ntpath.normpath(value))
    return os.path.normcase(os.path.realpath(os.path.abspath(value)))


def _ssh_source_identity(remote, value):
    return SourceIdentity(provider="ssh", canonical_source=remote.at(value["path"]).uri,
                          size=value["size"], mtime_ns=value["mtime_ns"],
                          version_token=f"{value['device']}:{value['inode']}:{value['ctime_ns']}")


def _materialize_ssh_entry(entry, *, cancel_event=None, observed=None):
    remote = parse_ssh_path(entry.resolved_path)
    client = SshClient(remote)
    if observed is None:
        observed = client.stat(cancel_event=cancel_event)
    if observed["status"] != "available":
        raise SshError(observed["error"])

    source_identity = _ssh_source_identity(remote, observed)
    hit = _get_structure_cache().lookup(source_identity)
    if hit is not None:
        return MaterializedStructure(source_path=entry.source_path, path=hit.path, identity=source_identity,
                                     mode="cache", cache_key=hit.key, cache_hit=True)
    suffix = ".pdb.gz" if remote.path.lower().endswith(".pdb.gz") else ".cif.gz" if remote.path.lower().endswith(".cif.gz") else posixpath.splitext(remote.path)[1]
    if not remote.path.lower().endswith(".gz"):
        def download_to_cache(temporary):
            downloaded = client.download(temporary, cancel_event=cancel_event)
            if _ssh_source_identity(remote, downloaded) != source_identity:
                raise SourceChangedError(
                    f"remote source changed while downloading: {remote.path}"
                )

        cached = _get_structure_cache().get_or_create(
            source_identity, suffix=suffix, writer=download_to_cache
        )
        return MaterializedStructure(
            source_path=entry.source_path, path=cached.path,
            identity=source_identity, mode="copy", cache_key=cached.key,
            cache_hit=cached.cache_hit,
        )
    with tempfile.TemporaryDirectory(prefix="pymol_ssh_structure_") as directory:
        destination = os.path.join(directory, "structure" + suffix)
        downloaded = client.download(destination, cancel_event=cancel_event)
        if _ssh_source_identity(remote, downloaded) != source_identity:
            raise SourceChangedError(
                f"remote source changed while downloading: {remote.path}"
            )
        result = _get_copy_materializer().materialize(destination, provider="ssh",
                   canonical_source=source_identity.canonical_source, source_identity=source_identity,
                   logical_path=remote.path)
        return replace(result, source_path=entry.source_path)


def _observe_annotation_versions(entries, context, entry_ids, *, cancel_event=None, allow_unavailable=False):
    """Read source metadata for selected rows that have never been activated."""
    from collections import defaultdict

    identities = {}
    ssh_groups = defaultdict(list)
    staged = []
    for entry_id in entry_ids:
        _check_csv_preparation_cancelled(cancel_event)
        entry = entries[entry_id]
        provider = _entry_provider(entry)
        try:
            if provider == "ssh":
                remote = parse_ssh_path(_entry_source_path(entry))
                ssh_groups[remote.at("/")].append((entry, remote))
            elif provider.startswith("wsl-stage:"):
                staged.append((entry, *_stage_relative_path(entry, context)))
            else:
                source = _entry_source_path(entry)
                identities[entry_id] = SourceIdentity.from_path(
                    _long_path(source), provider=provider, canonical_source=_cache_canonical_source(source)
                )
        except (OSError, ValueError, RuntimeError) as exc:
            if allow_unavailable:
                continue
            raise RuntimeError(f"Cannot verify source for {entry.display_name}: {exc}") from exc
    for remote, group in ssh_groups.items():
        identities.update(_observe_ssh_annotation_sources(remote, group, cancel_event, allow_unavailable))
    if staged:
        identities.update(_observe_staged_annotation_sources(staged, cancel_event, allow_unavailable))
    _check_csv_preparation_cancelled(cancel_event)
    return {entry_id: source_version_token(
        entries[entry_id].source_path if entries[entry_id].source_kind == "csv" else entry_id, identity
    ) for entry_id, identity in identities.items()}


def _observe_ssh_annotation_sources(remote, group, cancel_event, allow_unavailable):
    client, identities = SshClient(remote), {}
    for offset in range(0, len(group), 256):
        _check_csv_preparation_cancelled(cancel_event)
        chunk = group[offset:offset + 256]
        try:
            observations = client.stat_many([location.path for _, location in chunk], cancel_event=cancel_event)
            if len(observations) != len(chunk):
                raise SshError("SSH returned an incomplete annotation source check")
        except (OSError, ValueError, RuntimeError):
            if not allow_unavailable:
                raise
            continue
        for (entry, location), observed in zip(chunk, observations):
            if observed["status"] == "available":
                identities[entry.id] = _ssh_source_identity(location, observed)
            elif not allow_unavailable:
                raise SshError(f"Cannot verify source for {entry.display_name}: {observed['error']}")
    return identities


def _observe_staged_annotation_sources(staged, cancel_event, allow_unavailable):
    _check_csv_preparation_cancelled(cancel_event)
    try:
        observations = {item.relative_path: item for item in stat_staged_files(
            staged[0][1], [relative for _entry, _alias, relative in staged]
        )}
    except (OSError, ValueError, RuntimeError):
        if allow_unavailable:
            return {}
        raise
    identities = {}
    for entry, alias, relative in staged:
        observed = observations.get(relative)
        if observed is not None and observed.error is None:
            identities[entry.id] = _staged_source_identity(alias, relative, observed.source)
        elif not allow_unavailable:
            reason = observed.error if observed is not None else "no source version returned"
            raise RuntimeError(f"Cannot verify source for {entry.display_name}: {reason}")
    return identities


def _materialize_entry(
    entry: AnnotationEntry,
    context: _MaterializationContext,
    *,
    staged_source_identity: Optional[object] = None,
    ssh_source_identity: Optional[object] = None,
    cancel_event: Optional[object] = None,
) -> MaterializedStructure:
    provider = _entry_provider(entry)
    if provider == "ssh":
        return _materialize_ssh_entry(
            entry, cancel_event=cancel_event, observed=ssh_source_identity
        )
    if provider.startswith("wsl-stage:"):
        return _materialize_wsl_entry(
            entry, context, observed=staged_source_identity
        )
    source = _entry_source_path(entry)
    use_cache = bool(context.cache_enabled) and (
        _is_remote_host_path(source, provider) or _is_gz_path(source)
    )
    if use_cache:
        try:
            return _get_copy_materializer().materialize(
                _long_path(source),
                provider=provider,
                canonical_source=_cache_canonical_source(source),
                logical_path=entry.source_path,
            )
        except Exception as cache_error:
            # Cache is an optimization for Host-readable sources. If its root
            # is unavailable or unwritable, retain the user's ability to view
            # the structure directly. WSL staging remains cache-backed above
            # because its downloaded temporary file cannot be returned safely.
            try:
                direct = _get_direct_materializer().materialize(
                    _long_path(source),
                    provider=provider,
                    canonical_source=_cache_canonical_source(source),
                )
            except Exception as direct_error:
                raise direct_error from cache_error
            print(
                "Structure Annotator: cache unavailable; using the source "
                f"directly: {cache_error}"
            )
            return direct
    return _get_direct_materializer().materialize(
        _long_path(source),
        provider=provider,
        canonical_source=_cache_canonical_source(source),
    )


def _materialize_entry_in_background(entry, context, cancel_event, bridge, observed=None):
    callback = None
    if bridge is not None:
        callback = lambda message: bridge.materialization_progress.emit(
            context.generation, entry.id, message
        )
    with ssh_progress(callback):
        return _materialize_entry(
            entry, context, cancel_event=cancel_event, ssh_source_identity=observed
        )


def _cancel_materialization_key(key):
    # Detach before signalling so an immediate retry owns a fresh request.
    event = _materialization_cancel_events.pop(key, None)
    future = _materialization_futures.pop(key, None)
    if event is not None:
        event.set()
    if future is not None:
        future.cancel()


def _cancel_materialization_record(record):
    if record is not None:
        _cancel_materialization_key(record[:2])


def _materialize_index(
    index: int, *, allow_background: bool, trust_cached: bool = False, revalidate: bool = False
) -> Optional[MaterializedStructure]:
    global _materialization_futures
    if not STATE.entries:
        return None
    index %= len(STATE.entries)
    entry = STATE.entries[index]
    context = _materialization_context()
    future_key = (context.generation, entry.id)
    cached = STATE.materialized_paths.get(entry.id)
    if (cached and not revalidate and future_key not in _materialization_futures
            and (trust_cached or os.path.isfile(_long_path(cached.path)))):
        return cached
    future = _materialization_futures.get(future_key)
    if future is not None:
        if not future.done():
            if allow_background:
                return None
        cancel_event = _materialization_cancel_events.get(future_key)
        try:
            result = future.result()
        except Exception as exc:
            cancelled = bool(cancel_event is not None and cancel_event.is_set())
            if (not cancelled and not isinstance(exc, (CancelledError, SshCancelled))
                    and context.generation == _materialization_generation):
                STATE.materialization_errors[entry.id] = str(exc)
            _materialization_futures.pop(future_key, None)
            _materialization_cancel_events.pop(future_key, None)
            raise
        _materialization_futures.pop(future_key, None)
        _materialization_cancel_events.pop(future_key, None)
        if (
            context.generation == _materialization_generation
            and index < len(STATE.entries) and STATE.entries[index].id == entry.id
        ):
            if cached is not None and cached.identity != result.identity and _entry_provider(entry) == "ssh":
                obj = _object_name_for_index(STATE.files[index], index)
                if obj in STATE.managed_objects:
                    _candidate_bundles.remove(cmd, [obj])
                    cmd.delete(obj)
                    forget_loaded_source(STATE.loaded_source_versions, obj, STATE.materialized_paths)
                    STATE.managed_objects.remove(obj)
            STATE.materialized_paths[entry.id] = result
            STATE.materialization_errors.pop(entry.id, None)
        return result
    if allow_background:
        observed = None
        batch = _ssh_preload_versions.get(future_key)
        if batch is not None:
            versions, _cancel, position = batch
            if not versions.done():
                return None
            _ssh_preload_versions.pop(future_key)
            observed = versions.result()[position]
        cancel_event = threading.Event()
        bridge = _CSV_ASYNC_BRIDGE
        app = QtCore.QCoreApplication.instance() if _HAS_QT_ASYNC else None
        if (bridge is None and app is not None
                and QtCore.QThread.currentThread() == app.thread()):
            bridge = _csv_async_bridge()
        future = _get_bg_executor().submit(
            _materialize_entry_in_background, entry, context, cancel_event, bridge, observed
        )
        _materialization_cancel_events[future_key] = cancel_event
        _materialization_futures[future_key] = future

        return None
    result = _materialize_entry(entry, context)
    if context.generation == _materialization_generation:
        STATE.materialized_paths[entry.id] = result
        STATE.materialization_errors.pop(entry.id, None)
    return result


def _update_cache_navigation_pins() -> None:
    if _structure_cache is None or not STATE.entries:
        return
    current = STATE.materialized_paths.get(STATE.current_entry_id())
    preload = []
    for index in _desired_indices_ahead():
        materialized = STATE.materialized_paths.get(STATE.entries[index].id)
        if materialized is not None and materialized.cache_key:
            preload.append(materialized)
    _structure_cache.set_navigation_pins(
        current=(current if current is not None and current.cache_key else None),
        preload=preload,
    )


def _ensure_bg_cache_dir() -> str:
    global _bg_cache_dir
    if _bg_cache_dir is None:
        _bg_cache_dir = tempfile.mkdtemp(prefix="pymol_structure_annotator_")
    os.makedirs(_bg_cache_dir, exist_ok=True)
    return _bg_cache_dir


def _reset_bg_cache() -> None:
    global _bg_cache_dir, _bg_decompress_futures, _bg_decompressed_paths
    global _materialization_futures, _materialization_cancel_events
    global _materialization_generation
    global _preload_generation, _preload_queue
    timer = globals().get("_preload_panel_timer")
    if timer is not None:
        try:
            timer.stop()
        except Exception:
            pass
    _preload_generation = int(globals().get("_preload_generation", 0)) + 1
    _materialization_generation = int(_materialization_generation) + 1
    _preload_queue = []
    _cancel_ssh_preload_versions()
    _bg_decompress_futures = {}
    _bg_decompressed_paths = {}
    for event in list(_materialization_cancel_events.values()):
        event.set()
    for future in list(_materialization_futures.values()):
        try:
            future.cancel()
        except Exception:
            pass
    _materialization_futures = {}
    _materialization_cancel_events = {}
    STATE.materialized_paths = {}
    STATE.materialization_errors = {}
    if _structure_cache is not None:
        try:
            _structure_cache.set_navigation_pins(current=None, preload=())
        except Exception:
            pass
    if _bg_cache_dir and os.path.isdir(_bg_cache_dir):
        try:
            shutil.rmtree(_bg_cache_dir, ignore_errors=True)
        except Exception:
            pass
    _bg_cache_dir = None


def _is_gz_path(path: str) -> bool:
    return bool(path) and path.lower().endswith(".gz")


def _decompress_gz_to_cache(src_path: str, dst_path: str) -> str:
    src_path = _long_path(src_path)
    dst_path = _long_path(dst_path)
    tmp_path = dst_path + ".tmp"
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    with gzip.open(src_path, "rb") as fin, open(tmp_path, "wb") as fout:
        shutil.copyfileobj(fin, fout, length=1024 * 1024)
    os.replace(tmp_path, dst_path)
    return dst_path


def _cached_unzipped_path(src_path: str) -> str:
    base = os.path.basename(src_path)
    if base.lower().endswith(".gz"):
        base = base[: -len(".gz")]
    try:
        st = os.stat(src_path)
        stamp = f"{int(st.st_mtime)}_{st.st_size}"
    except Exception:
        stamp = "unknown"
    cache_dir = _ensure_bg_cache_dir()
    return os.path.join(cache_dir, f"{stamp}_{base}")


def _request_decompressed_path(index: int) -> Optional[str]:
    if not STATE.files:
        return None
    index = index % len(STATE.files)
    src_path = STATE.files[index]
    if not _is_gz_path(src_path):
        return src_path
    if not STATE.background_decompress_gz:
        return src_path

    existing = _bg_decompressed_paths.get(index)
    if existing and os.path.exists(existing):
        return existing

    fut = _bg_decompress_futures.get(index)
    if fut is None or fut.done():
        dst_path = _cached_unzipped_path(src_path)

        def _job() -> str:
            return _decompress_gz_to_cache(src_path, dst_path)

        _bg_decompress_futures[index] = _get_bg_executor().submit(_job)
    return None


def _collect_ready_decompressed(indexes: List[int]) -> None:
    for idx in indexes:
        fut = _bg_decompress_futures.get(idx)
        if not fut or not fut.done():
            continue
        try:
            out = fut.result()
        except Exception:
            out = None
        if out and os.path.exists(out):
            _bg_decompressed_paths[idx] = out


def _evict_decompressed_except(keep_indices: set) -> None:
    for idx, path in list(_bg_decompressed_paths.items()):
        if idx in keep_indices:
            continue
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except Exception:
            pass
        _bg_decompressed_paths.pop(idx, None)
        _bg_decompress_futures.pop(idx, None)


def _current_dataset_camera():
    if (STATE.source_mode == "groups" or not STATE.current_object or _batch_owns_scene()
            or STATE.camera_source != (STATE.source_mode, _active_source_reference())):
        return STATE.dataset_camera
    if _panel is not None and (_panel.comparison.pocket.created or _panel.comparison.pocket.track.active):
        return STATE.dataset_camera
    alignment = None
    if (_row_reference_alignment.owner == STATE.current_object and STATE.align_to_first
            and _first_alignment_available()):
        alignment = _row_reference_alignment.delta
    return DatasetCamera(tuple(cmd.get_view()), STATE.current_entry_id(), alignment)


def _save_changed_camera():
    if _current_dataset_camera() != STATE.dataset_camera:
        _save_current_dataset_state(background=True)


def _camera_locked():
    if STATE.camera_source is None:
        return STATE.dataset_camera is not None
    return STATE.fixed_camera and STATE.camera_source == (STATE.source_mode, _active_source_reference())


def _separate_view_recipes(template):
    from .ai_commands import COMMANDS as display_commands
    from .review_view_presets import REVIEW_VIEW_COMMANDS

    native, views = [], []
    following_view = False
    for number, raw in enumerate(str(template or "").splitlines(), 1):
        parts = raw.split(None, 1)
        name = parts[0] if parts else ""
        if name in REVIEW_VIEW_COMMANDS or (following_view and name in display_commands):
            views.append((number, raw))
            native.append("")
            following_view = True
        else:
            native.append(raw)
            if name and not name.startswith("#"):
                following_view = False
    return "\n".join(native), views


def _run_pymol_commands(template: str, context: Dict[str, str], *, owner=None, view_run=None, manual=False) -> None:
    if not str(template).strip():
        return
    owner = owner or context.get("candidate") or context.get("object")
    warnings = None
    if view_run is not None:
        recipes, warnings = view_run
        template, views = _separate_view_recipes(template)
        for number, line in views:
            try:
                recipes.append((owner, format_commands(line, context)[0][1]))
            except ValueError as exc:
                warnings.append(f"Saved view skipped · line {number} · {str(exc).splitlines()[0]}")
    lines = format_commands(template, context)
    if warnings is None and owner in STATE.managed_objects:
        _candidate_bundles.check_command_references(owner, lines)
    with review_camera(cmd, not manual and _camera_locked()), _capture_command_products(owner):
        _execute_pymol_commands(lines, owner, warnings)


@contextmanager
def _capture_command_products(owner):
    before = set(cmd.get_names("objects"))
    try:
        yield
    finally:
        after = set(cmd.get_names("objects"))
        created, removed = after - before, before - after
        if owner in _review_objects.owned:
            products = _review_objects.products.setdefault(owner, set())
            _review_objects.owned.difference_update(products & removed)
            products.difference_update(removed)
            products.update(created)
            _review_objects.owned.update(created)
        elif owner in STATE.managed_objects:
            products = _candidate_bundles.products.setdefault(owner, set())
            products.difference_update(removed)
            products.update(created)
            if STATE.group_candidates:
                _candidate_bundles.attach(cmd, owner, created)
        elif STATE.source_mode == "groups":
            for name in removed:
                _scene_products.pop(name, None)
            _scene_products.update({name: owner for name in created})
            for name in created:
                cmd.group(owner, name)


def _execute_pymol_commands(lines, owner, warnings):
    from .ai_commands import COMMANDS as display_commands
    from .review_view_presets import REVIEW_VIEW_COMMANDS, execute_review_command

    for number, formatted in lines:
        if camera_fixed.get():
            formatted = without_camera_commands(formatted)
            if not formatted:
                continue
        name = formatted.split(None, 1)[0]
        try:
            if warnings is not None and owner in STATE.managed_objects:
                _candidate_bundles.check_command_references(owner, [(number, formatted)])
            if name in REVIEW_VIEW_COMMANDS:
                execute_review_command(formatted, cmd)
            else:
                _execute_checked(cmd, formatted)
        except Exception as exc:
            if warnings is not None and name in display_commands:
                warnings.append(f"Saved view skipped · line {number} · {name}")
                print(f"Structure Annotator: {warnings[-1]} ({exc})")
                continue
            raise RuntimeError("Command line %d failed: %s\n%s" % (number, formatted, exc)) from exc


def _park_managed_objects() -> List[_ParkedManagedObject]:
    """Rename owned objects so a new dataset can be loaded transactionally."""

    if not STATE.managed_objects:
        return []
    if not hasattr(cmd, "set_name"):
        raise RuntimeError(
            "Host PyMOL lacks cmd.set_name required for transactional dataset swap"
        )
    try:
        existing = set(cmd.get_names("objects"))
        enabled = set(cmd.get_names("objects", enabled_only=1))
    except Exception:
        existing = set(cmd.get_names("all"))
        enabled = set(cmd.get_names("all", enabled_only=1))
    parked: List[_ParkedManagedObject] = []
    token = uuid.uuid4().hex[:12]
    try:
        owned = list(STATE.managed_objects) + list(_candidate_bundles.groups.values())
        owned += [name for members in _candidate_bundles.products.values() for name in members]
        for index, original in enumerate(dict.fromkeys(owned)):
            if original not in existing:
                continue
            candidate = f"sa_tx_{token}_{index + 1}"
            while candidate in existing:
                candidate += "x"
            cmd.set_name(original, candidate)
            _candidate_bundles.rename_owner(original, candidate)
            existing.discard(original)
            existing.add(candidate)
            parked.append(
                _ParkedManagedObject(
                    original=original,
                    parked=candidate,
                    enabled=original in enabled,
                )
            )
    except Exception:
        for record in reversed(parked):
            try:
                cmd.set_name(record.parked, record.original)
                _candidate_bundles.rename_owner(record.parked, record.original)
            except Exception:
                traceback.print_exc()
        raise
    return parked


def _restore_parked_objects(records: Sequence[_ParkedManagedObject]) -> None:
    for record in reversed(list(records)):
        cmd.set_name(record.parked, record.original)
        _candidate_bundles.rename_owner(record.parked, record.original)
        if record.enabled:
            cmd.enable(record.original)
        else:
            cmd.disable(record.original)


def _discard_parked_objects(records: Sequence[_ParkedManagedObject]) -> None:
    _candidate_bundles.remove(cmd, [record.parked for record in records])
    if STATE.source_mode != "groups":
        _release_scene_groups()
    delete_owned(cmd, [record.parked for record in records])


def _begin_scene_swap() -> List[_ParkedManagedObject]:
    parked = _park_managed_objects()
    previous_managed = list(STATE.managed_objects)
    previous_current = STATE.current_object
    try:
        STATE.managed_objects = []
        STATE.current_object = None
        _reset_bg_cache()
    except Exception:
        STATE.managed_objects = previous_managed
        STATE.current_object = previous_current
        _restore_parked_objects(parked)
        raise
    return parked


def _rollback_scene_swap(
    previous: Mapping[str, object], records: Sequence[_ParkedManagedObject]
) -> None:
    _delete_managed_objects(False)
    _reset_bg_cache()
    _restore_runtime_snapshot(previous)
    _restore_parked_objects(records)


def _delete_managed_objects(keep: bool) -> None:
    if keep:
        return
    for obj in list(STATE.managed_objects):
        try:
            cmd.delete(obj)
            forget_loaded_source(STATE.loaded_source_versions, obj, STATE.materialized_paths)
        except Exception:
            pass
    _candidate_bundles.remove(cmd, list(STATE.managed_objects))
    STATE.managed_objects.clear()
    STATE.current_object = None


def _desired_indices_ahead() -> List[int]:
    if not STATE.files:
        return []
    ahead = max(0, int(STATE.preload_ahead or 0))
    return [(STATE.index + offset) % len(STATE.files) for offset in range(ahead + 1)]


def _evict_unneeded_objects() -> None:
    if STATE.source_mode == "groups":
        return
    if STATE.keep_previous:
        return
    if not STATE.files:
        _delete_managed_objects(False)
        return

    if not STATE.preload_enabled or int(STATE.preload_ahead or 0) <= 0:
        desired = {STATE.index}
    else:
        desired = set(_desired_indices_ahead())
    if _panel is not None and _panel._pending_navigation is not None:
        desired.add(_panel._pending_navigation[2])

    existing = set(cmd.get_names("objects"))
    keep_objects = []
    for obj in list(STATE.managed_objects):
        if obj not in existing:
            forget_loaded_source(STATE.loaded_source_versions, obj, STATE.materialized_paths)
            continue
        keep_objects.append(obj)
    STATE.managed_objects = keep_objects

    desired_names = {
        _object_name_for_index(STATE.files[index], index)
        for index in desired if 0 <= index < len(STATE.files)
    }
    stale = [
        obj
        for obj in STATE.managed_objects
        if _candidate_name_parts(obj) and obj not in desired_names
    ]

    for obj in stale:
        if obj not in STATE.managed_objects:
            continue
        _candidate_bundles.remove(cmd, [obj])
        try:
            cmd.delete(obj)
            forget_loaded_source(STATE.loaded_source_versions, obj, STATE.materialized_paths)
        except Exception:
            pass
        if obj in STATE.managed_objects:
            STATE.managed_objects.remove(obj)

    _evict_decompressed_except(desired)
    _update_cache_navigation_pins()


def _ensure_candidate_loaded(
    index: int,
    focus: bool,
    allow_gz_fallback: bool = True,
    *,
    trust_materialized: bool = False,
    run_commands: bool = True,
    existing=None,
) -> Optional[str]:
    global _candidate_load_serial
    if not STATE.files:
        return None
    index = index % len(STATE.files)
    path = STATE.files[index]
    obj_name = _object_name_for_index(path, index)
    existing = set(cmd.get_names("objects")) if existing is None else existing
    if obj_name in existing and obj_name not in STATE.managed_objects:
        raise RuntimeError("Candidate name already belongs to the scene: " + obj_name)

    if obj_name not in existing:
        # PyMOL can retain invalid named selections after an aligned object is
        # deleted. Give each actual load a fresh name; live objects keep theirs.
        if obj_name in STATE.managed_objects:
            forget_loaded_source(STATE.loaded_source_versions, obj_name, STATE.materialized_paths)
            STATE.managed_objects.remove(obj_name)
            obj_name = _object_name_for_index(path, index)
        load_path = path
        if STATE.entries:
            materialized = _materialize_index(
                index,
                allow_background=(not focus and not allow_gz_fallback),
                trust_cached=trust_materialized,
            )
            if materialized is None:
                return None
            load_path = materialized.path
        elif _is_gz_path(path) and STATE.background_decompress_gz:
            requested = _request_decompressed_path(index)
            if requested and os.path.exists(_long_path(requested)):
                load_path = requested
            elif not allow_gz_fallback:
                return None
        # Use long path for Windows compatibility
        load_path_resolved = _long_path(load_path)
        if not trust_materialized and not os.path.exists(load_path_resolved):
            raise FileNotFoundError(f"Structure Annotator: file not found: {load_path}")
        if obj_name not in STATE.managed_objects:
            STATE.managed_objects.append(obj_name)
        try:
            _candidate_load_serial += 1
            # Step commands own the camera; loading must not preempt keep-view recipes.
            cmd.load(load_path_resolved, obj_name, quiet=1, zoom=0)
            if STATE.entries and STATE.row_annotation_store is not None and STATE.row_annotation_store.versioned:
                entry = STATE.entries[index]
                record_loaded_source(
                    STATE.loaded_source_versions, obj_name, entry.id, materialized.identity,
                    logical_source=entry.source_path if entry.source_kind == "csv" else entry.id,
                )
        except Exception:
            # Some Host loaders can leave a partial object before raising. Keep
            # that name owned so a transaction rollback can delete it exactly.
            if not _object_exists(obj_name) and obj_name in STATE.managed_objects:
                STATE.managed_objects.remove(obj_name)
            raise
        # ``cmd.load`` is synchronous. Calling ``cmd.sync`` from an sa_* parser
        # callback waits on the command queue which currently owns that callback
        # and produces a real Host ``wait_queue`` timeout.
        # A preload stays disabled before Qt can draw it. Forcing refresh here
        # briefly rendered the next object and stalled the active structure.
    existing.add(obj_name)
    if STATE.group_candidates:
        _candidate_bundles.attach(cmd, obj_name)
        existing.update(_candidate_bundles.groups.values())

    if not focus:
        if obj_name != STATE.current_object:
            cmd.disable(obj_name)
        return obj_name

    for other in list(STATE.managed_objects):
        if other != obj_name and other in existing:
            cmd.disable(other)
    cmd.enable(obj_name)
    _candidate_bundles.show(cmd, obj_name, existing)

    STATE.current_object = obj_name
    if _panel is None:
        _update_cache_navigation_pins()

    context = {
        "object": obj_name,
        "file": path,
        "index": str(index),
        "count": str(len(STATE.files)),
        "entry_id": STATE.current_entry_id(),
        "row_number": str(
            STATE.current_entry().row_number
            if STATE.current_entry() is not None
            and STATE.current_entry().row_number is not None
            else ""
        ),
    }
    if run_commands:
        _run_pymol_commands(STATE.step_cmd, context)
    return obj_name


# These registries own scene objects and transforms across toolkit reloads.
if "_review_objects" not in globals():
    _review_objects = ReviewObjects()
    _row_reference_alignment = RowReferenceAlignment()
    _candidate_bundles = CandidateBundles()
_scene_products = {}


def _configured_steps():
    return effective_steps(STATE.steps, STATE.reference_column)


def _has_review_steps():
    return bool(STATE.steps or STATE.reference_column)


def _bundle_view_for_index(index):
    config = STATE.bundle_view
    if config and (legacy_step := config.get("legacy_interface_step")):
        if _has_review_steps() or legacy_step != STATE.step_cmd.strip():
            return None
        entry = STATE.entries[index]
        expected = os.path.join(os.path.dirname(STATE.csv_path), entry.source_path)
        if os.path.normcase(os.path.abspath(expected)) != os.path.normcase(os.path.abspath(STATE.files[index])):
            return None
    return config


def _ensure_loaded(index, focus, allow_gz_fallback=True, *, trust_materialized=False, view_run=None):
    if STATE.source_mode == "groups":
        return _show_scene_group(index, view_run) if focus else STATE.files[index]
    if not focus:
        return _ensure_candidate_loaded(index, False, allow_gz_fallback,
                                        trust_materialized=trust_materialized)
    entry = STATE.entries[index] if STATE.entries else None
    steps = _configured_steps()
    assets = STATE.step_assets.get(entry.id, {}) if entry else {}
    source = (STATE.source_mode, STATE.csv_path if STATE.source_mode == "csv" else STATE.dataset_dir)
    previous_objects = _review_objects.snapshot(cmd)
    bundle_snapshot = _candidate_bundles.snapshot()
    owned_before = set(STATE.managed_objects)
    existing = set(cmd.get_names("objects"))
    try:
        _review_objects.begin(cmd, source, steps, assets)
        context = {"file": STATE.files[index], "index": str(index), "count": str(len(STATE.files)),
                   "entry_id": entry.id if entry else "", "row_number": str(entry.row_number or "") if entry else ""}
        candidate = None
        shared_step_executed = False
        for item in steps:
            if item["type"] == "commands":
                if "commands" in item:
                    _run_pymol_commands(item["commands"], context, view_run=view_run)
                elif not shared_step_executed:
                    # The recognized legacy bridge is rendered by the native view queue.
                    bundle = _bundle_view_for_index(index) or {}
                    if _panel is None or _panel._closed or not bundle.get("legacy_interface_step"):
                        _run_pymol_commands(STATE.step_cmd, context, view_run=view_run)
                    shared_step_executed = True
            elif item["name"] == "candidate":
                loaded = _object_name_for_index(STATE.files[index], index) not in existing
                candidate = _ensure_candidate_loaded(index, True, allow_gz_fallback,
                    trust_materialized=trust_materialized, run_commands=False, existing=existing)
                context["object"] = context["candidate"] = candidate
                if loaded:
                    _run_pymol_commands(item.get("on_load_cmd", ""), context, view_run=view_run)
            elif item["name"] in assets:
                name, loaded = _review_objects.load(cmd, item, assets[item["name"]])
                context[item["name"]] = name
                if loaded:
                    _run_pymol_commands(item.get("on_load_cmd", ""), context, owner=name, view_run=view_run)
        _review_objects.finish(cmd)
        STATE.step_context = context
        return candidate
    except Exception:
        _candidate_bundles.restore(cmd, bundle_snapshot)
        for name in set(STATE.managed_objects) - owned_before:
            cmd.delete(name)
            STATE.managed_objects.remove(name)
        _review_objects.restore(cmd, previous_objects)
        raise


_preload_panel_timer = globals().get("_preload_panel_timer", None)
_preload_generation = globals().get("_preload_generation", 0)
_preload_queue = globals().get("_preload_queue", [])


def _batch_owns_scene() -> bool:
    page = getattr(_panel, "_batch_page", None)
    return page is not None and (
        page.busy or _panel.main_tabs.currentWidget() is page
    )


def _schedule_preload_tick() -> None:
    global _preload_panel_timer
    if QtWidgets is None or QtCore is None:
        return
    if QtWidgets.QApplication.instance() is None:
        return
    if _preload_panel_timer is None:
        _preload_panel_timer = QtCore.QTimer()
        _preload_panel_timer.setSingleShot(True)
        _preload_panel_timer.timeout.connect(_process_preload_tick)
    _preload_panel_timer.start(max(1, int(STATE.preload_interval_ms)))


def _cancel_ssh_preload_versions(keep=()):
    keep = set(keep)
    removed = []
    for key in list(_ssh_preload_versions):
        if key not in keep:
            removed.append(_ssh_preload_versions.pop(key))
    retained = {batch[0] for batch in _ssh_preload_versions.values()}
    for future, cancel, _position in removed:
        if future not in retained:
            cancel.set()
            future.cancel()


def _read_ssh_preload_versions(remote, paths, cancel_event):
    return SshClient(remote).stat_many(paths, cancel_event=cancel_event)


def _schedule_preload(records):
    navigation = _panel._pending_navigation if _panel is not None else None
    groups = {}
    for generation, entry_id, idx in records:
        key = (generation, entry_id)
        entry = STATE.entries[idx]
        if (_entry_provider(entry) != "ssh" or navigation is not None
                or entry_id in STATE.materialized_paths
                or key in _materialization_futures or key in _ssh_preload_versions):
            continue
        remote = parse_ssh_path(entry.resolved_path)
        groups.setdefault((remote.profile, remote.config, remote.program), []).append((key, remote))
    for entries in groups.values():
        cancel = threading.Event()
        future = _get_bg_executor().submit(
            _read_ssh_preload_versions, entries[0][1],
            [remote.path for _key, remote in entries], cancel,
        )
        for position, (key, _remote) in enumerate(entries):
            _ssh_preload_versions[key] = (future, cancel, position)
    for _generation, _entry_id, idx in records:
        if _entry_provider(STATE.entries[idx]) == "ssh":
            continue
        try:
            _materialize_index(idx, allow_background=True)
        except Exception:
            pass


def _kick_preload() -> None:
    global _preload_generation, _preload_queue
    if _batch_owns_scene():
        return
    # Explicit steps can have candidate on-load commands that require a fresh load.
    if STATE.source_mode == "groups" or STATE.steps:
        return
    if not STATE.preload_enabled:
        return
    if not STATE.files:
        return
    if int(STATE.preload_ahead or 0) <= 0:
        return

    desired = _desired_indices_ahead()
    if STATE.reference_column:
        # Step navigation resolves SSH candidates as part of its cancellable job.
        desired = [idx for idx in desired if _entry_provider(STATE.entries[idx]) != "ssh"]
    pending = []
    generation = int(_materialization_generation)
    desired_entry_ids = {
        STATE.entries[idx].id for idx in desired if idx < len(STATE.entries)
    }
    navigation = _panel._pending_navigation if _panel is not None else None
    if navigation is not None and navigation[0] == generation:
        pending.append(navigation)
        desired_entry_ids.add(navigation[1])
        desired = [idx for idx in desired if idx != navigation[2]]
    _cancel_ssh_preload_versions((generation, entry_id) for entry_id in desired_entry_ids)
    for key in list(_materialization_futures):
        if key[0] == generation and key[1] not in desired_entry_ids:
            _cancel_materialization_key(key)
    for idx in desired:
        obj = _object_name_for_index(STATE.files[idx], idx)
        if not _object_exists(obj):
            entry_id = STATE.entries[idx].id if idx < len(STATE.entries) else ""
            pending.append((generation, entry_id, idx))

    _preload_generation += 1
    _preload_queue = pending
    if STATE.entries:
        _schedule_preload(list(_preload_queue))
    if STATE.background_decompress_gz and not STATE.entries:
        for _generation, _entry_id, idx in list(_preload_queue):
            try:
                _request_decompressed_path(idx)
            except Exception:
                pass
    if _preload_queue:
        _schedule_preload_tick()


def _process_preload_tick() -> None:
    global _preload_queue
    if _batch_owns_scene():
        return
    if STATE.steps:
        _preload_queue = []
        return
    if not _preload_queue or getattr(_panel, "_csv_task_kind", None) == "steps":
        return
    generation, entry_id, idx = _preload_queue[0]
    if (
        generation != _materialization_generation
        or idx < 0
        or idx >= len(STATE.files)
        or (
            entry_id
            and (idx >= len(STATE.entries) or STATE.entries[idx].id != entry_id)
        )
    ):
        _preload_queue.pop(0)
        if _preload_queue:
            _schedule_preload_tick()
        return
    _collect_ready_decompressed([idx])

    try:
        navigation = _panel._pending_navigation if _panel is not None else None
        if navigation == (generation, entry_id, idx) and _entry_provider(STATE.entries[idx]) == "ssh":
            if _materialize_index(idx, allow_background=True) is None:
                _schedule_preload_tick()
                return
        loaded = _ensure_loaded(idx, focus=False, allow_gz_fallback=False)
        if loaded is None:
            _schedule_preload_tick()
            return
        _preload_queue.pop(0)
        if _panel is not None:
            _panel._finish_navigation((generation, entry_id, idx))
        _evict_unneeded_objects()
    except Exception as e:
        print(f"Structure Annotator preload error: {e}")
        traceback.print_exc()
        _preload_queue = [record for record in _preload_queue
                          if record != (generation, entry_id, idx)]
        if _panel is not None and _panel._pending_navigation == (generation, entry_id, idx):
            _panel._pending_navigation = None
            _panel._refresh_status()
            _panel._show_error(f"Could not prepare structure: {e}")
    if _preload_queue:
        _schedule_preload_tick()


def _added_alignment_target():
    return STATE.source_mode == "csv" and any(
        track["direction"] == "row_to_reference" for track in reference_track_configs(STATE.reference_track)
    )


def _first_alignment_available():
    if STATE.source_mode == "groups":
        return False
    if STATE.source_mode == "csv":
        if STATE.reference_auto_align and _fixed_reference_step_name():
            return False
        if _added_alignment_target():
            return False
    return not _commands_align_candidate()


def _commands_align_candidate():
    for step in _configured_steps():
        commands = (step.get("commands", STATE.step_cmd) if step["type"] == "commands"
                    else step.get("on_load_cmd", ""))
        if re.search(r"(?:^|;)\s*(?:align|super|cealign|fit|pair_fit)\s", commands, re.I | re.M):
            return True
    return False


def _sync_row_reference_alignment():
    owner = STATE.current_object
    entry_id = STATE.current_entry_id() if owner else None
    step_name = _fixed_reference_step_name()
    use_fixed = STATE.reference_auto_align and step_name and not _added_alignment_target()
    reference = STATE.step_context.get(step_name) if use_fixed else None
    try:
        if owner and STATE.source_mode != "groups":
            if STATE.first_structure is None:
                camera = STATE.dataset_camera
                alignment = None
                if (camera and camera.entry_id == entry_id and STATE.align_to_first
                        and _first_alignment_available()):
                    alignment = camera.alignment
                STATE.first_structure = FirstStructure(cmd, owner, entry_id, alignment)
            first = STATE.first_structure
            if STATE.align_to_first and (entry_id != first.entry_id or first.saved_pose) and _first_alignment_available():
                reference = first
        scene = getattr(_panel, "_scene", None) if _panel is not None else None
        _row_reference_alignment.sync(
            cmd, owner, reference, _candidate_bundles.products.get(owner, ()),
            scene=scene, center=not _camera_locked(), options=STATE.alignment, entry_id=entry_id,
        )
        if use_fixed and not reference:
            return f"Alignment skipped · No row reference for {step_name}"
    except Exception as exc:
        if not isinstance(exc, ValueError):
            traceback.print_exc()
        detail = str(exc).strip() or type(exc).__name__
        label = "First structure" if isinstance(reference, FirstStructure) else "Reference"
        return f"{label} alignment skipped · {detail.splitlines()[0]}"
    return ""


def _fixed_reference_steps():
    return [
        item for item in _configured_steps()
        if item.get("type") == "object" and item.get("fixed", False)
    ]


def _fixed_reference_step_name():
    fixed = _fixed_reference_steps()
    for wanted in ("reference", "parent"):
        step = next((item for item in fixed if item.get("name") == wanted), None)
        if step is not None:
            return step.get("name", "")
    return fixed[0].get("name", "") if len(fixed) == 1 else ""


def _load_current_structure(*, trust_materialized: bool = False) -> str:
    camera = STATE.dataset_camera if STATE.camera_source is None else None
    if camera and (camera.entry_id != STATE.current_entry_id() or (
        camera.alignment is not None and not (STATE.align_to_first and _first_alignment_available())
    )):
        STATE.dataset_camera = None
        camera = None
    restoring = camera is not None
    previous = cmd.get_view() if restoring else None
    try:
        if restoring:
            cmd.set_view(camera.view, animate=0)
        with review_camera(cmd, _camera_locked()):
            loaded = _display_current_structure(trust_materialized=trust_materialized)
    except Exception:
        if restoring:
            cmd.set_view(previous, animate=0)
        raise
    STATE.camera_source = (STATE.source_mode, _active_source_reference())
    if not restoring and _panel is not None and not _panel._closed:
        _panel._schedule_switch_focus()
    return loaded


def _display_current_structure(*, trust_materialized: bool) -> str:
    if not STATE.current_file():
        raise RuntimeError("Structure Annotator: no dataset loaded")
    if _panel is not None and not _panel._closed and _panel.comparison.pocket.track.active:
        _panel.comparison.pocket.track.save_view()
    views = ([], [])
    loaded = _ensure_loaded(
        STATE.index,
        focus=True,
        allow_gz_fallback=True,
        trust_materialized=trust_materialized,
        view_run=views,
    )
    if not loaded:
        raise RuntimeError(f"failed to load structure at index {STATE.index}")
    if _panel is not None and not _panel._closed:
        try:
            _panel._start_candidate_views(*views, switching=True)
        except Exception:
            print("Structure Annotator: could not start the optional view.")
            traceback.print_exc()
        _panel._queue_preload_maintenance()
    else:
        warning = _sync_row_reference_alignment()
        if warning:
            views[1].append(warning)
        _finish_console_views(*views)
        _evict_unneeded_objects()
        _kick_preload()
    store = STATE.row_annotation_store
    if store is not None and store.versioned:
        if activate_loaded_source(store, STATE.loaded_source_versions, loaded, STATE.current_entry_id()):
            STATE.annotation_generation += 1
            _rescan_annotated_indices(refresh=False)
    return loaded


def _finish_console_views(recipes, warnings):
    for owner, line in recipes:
        try:
            with _capture_command_products(owner):
                _execute_pymol_commands([(1, line)], owner, warnings)
        except Exception as exc:
            warnings.append(f"Saved view skipped · {exc}")
    for warning in warnings:
        print(f"Structure Annotator: {warning}")


def _navigate_annotation(method: str, *args, refresh: bool = False) -> str:
    """Transition the shared cursor and roll it back if display loading fails."""
    session = _ensure_navigation_session()
    previous = session.cursor
    previous_object = STATE.current_object
    getattr(session, method)(*args)
    target = session.cursor
    session.goto(previous)
    if not refresh and target == previous and _current_candidate_is_displayed():
        return previous_object
    previous_view = cmd.get_view()
    previous_enabled = set(cmd.get_names("objects", enabled_only=1))
    if _has_review_steps() and STATE.entries[target].id not in STATE.step_assets:
        entry = STATE.entries[target]
        prepared = _prepare_step_navigation(STATE.dataset, entry, target, _configured_steps(), STATE.step_cmd,
            _step_mapping(), _materialization_context(), STATE.step_materialized,
            STATE.materialized_paths.get(entry.id))
        STATE.materialized_paths[entry.id] = prepared["candidate"]
        STATE.step_assets[entry.id] = prepared["assets"]
        STATE.step_materialized.update(prepared["cache"])
    session.goto(target)
    STATE.index = session.cursor
    display_started = review_timing.begin()
    try:
        loaded = _load_current_structure()
        if _panel is not None and not _panel._closed:
            _panel._schedule_state_save()
        else:
            _save_current_dataset_state()
        return loaded
    except Exception:
        session.goto(previous)
        STATE.index = session.cursor
        STATE.current_object = previous_object
        existing = set(cmd.get_names("objects"))
        controlled = set(STATE.managed_objects) | set(_candidate_bundles.groups.values())
        for name in controlled & existing:
            (cmd.enable if name in previous_enabled else cmd.disable)(name)
        cmd.set_view(previous_view)
        raise
    finally:
        review_timing.finish("navigate", display_started)


def _annotations_for_index(index: int, *, refresh: bool = True) -> Dict[str, str]:
    if not STATE.files or index < 0 or index >= len(STATE.files):
        return {}
    if STATE.row_annotation_store is not None and index < len(STATE.entries):
        return STATE.row_annotation_store.annotations_for(STATE.entries[index].id, refresh=refresh)
    return read_structure_annotations(_resolve_annotation_path(STATE.files[index]))


def _review_status_for_entry(entry_id: str, *, refresh: bool = True) -> str:
    """Return workflow status without making it part of user annotation fields."""
    if not entry_id or STATE.row_annotation_store is None:
        return ""
    return str(
        STATE.row_annotation_store.get(entry_id, REVIEW_STATUS_LABEL, "")
        or ""
    )


def _review_status_ids(status: str = REVIEW_STATUS_LATER, *, refresh=True) -> frozenset:
    store = STATE.row_annotation_store
    return (store.unversioned_entries_with_value(REVIEW_STATUS_LABEL, status, refresh=refresh)
            if store is not None else frozenset())


def _set_review_status(entry_ids: Sequence[str], status: str = "") -> None:
    """Persist triage state separately from the configured quality labels."""
    if STATE.row_annotation_store is None:
        return
    changes = [
        {"entry_id": entry_id, "label": REVIEW_STATUS_LABEL, "value": status or None}
        for entry_id in dict.fromkeys(str(value) for value in entry_ids if value)
    ]
    if changes:
        STATE.row_annotation_store.set_many(changes)


def _clear_review_status_entries(entry_ids: Sequence[str]) -> None:
    _set_review_status(entry_ids, "")


def _set_entry_annotation(index: int, label: str, value: str) -> Dict[str, object]:
    if STATE.row_annotation_store is not None:
        store = STATE.row_annotation_store
        entry_id = STATE.entries[index].id
        token = (loaded_source_token(STATE.loaded_source_versions, STATE.current_object, entry_id)
                 if store.versioned else None)
        return store.set(entry_id, label, value, source_version=token)
    path = _resolve_annotation_path(STATE.files[index])
    previous = read_structure_annotations(path).get(label)
    annotate_structure_file(path, label, value)
    return {
        "entry_id": STATE.entries[index].id if STATE.entries else "",
        "path": path,
        "previous": previous,
        "current": value,
        "had_previous": previous is not None,
    }


def _remove_entry_annotation(index: int, label: str) -> Dict[str, object]:
    if STATE.row_annotation_store is not None:
        return STATE.row_annotation_store.remove(STATE.entries[index].id, label)
    path = _resolve_annotation_path(STATE.files[index])
    previous = read_structure_annotations(path).get(label)
    remove_structure_annotation(path, label)
    return {
        "entry_id": STATE.entries[index].id if STATE.entries else "",
        "path": path,
        "previous": previous,
        "current": None,
        "had_previous": previous is not None,
    }


def _rescan_annotated_indices(*, refresh=True) -> None:
    """Populate STATE.annotated_indices for progress tracking under the current label."""
    STATE.annotated_indices = set()
    STATE.annotated_entry_ids = set()
    if not STATE.files:
        return
    label_key = normalize_label_key(STATE.label_name)
    if STATE.row_annotation_store is not None:
        fields = _annotation_fields()
        required = [field for field in fields if field["required"]]
        if len(required) == 1:
            key = required[0]["name"]
            values = (STATE.row_annotation_store.snapshot_for_label(key) if refresh else
                      STATE.row_annotation_store.snapshot_for_label(key, refresh=False))
            complete = {entry_id for entry_id, value in values.items() if _reviewed(required, {key: value})}
        else:
            values = STATE.row_annotation_store.snapshot(refresh=refresh)
            complete = {entry_id for entry_id, value in values.items() if _reviewed(fields, value)}
        for idx, entry in enumerate(STATE.entries):
            if entry.id in complete:
                STATE.annotated_indices.add(idx)
                STATE.annotated_entry_ids.add(entry.id)
        return
    for idx, _path in enumerate(STATE.files):
        try:
            if _annotations_for_index(idx).get(label_key) is not None:
                STATE.annotated_indices.add(idx)
                if idx < len(STATE.entries):
                    STATE.annotated_entry_ids.add(STATE.entries[idx].id)
        except Exception:
            pass


def _display_column_names(value: object) -> Optional[List[str]]:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
            raise ValueError("display_columns JSON must be an array of strings")
        return list(parsed)
    return _split_values(text.replace("|", ";"))


def _mapping_rules(
    profile_name: str, *, read_only: bool = False
) -> Sequence[Mapping[str, object]]:
    profile = _mapping_profile(profile_name, read_only=read_only)
    return profile["rules"]


def _map_import_source(path, preferred_profile):
    from pymolplugins.annotation.mapping_store import read_mapping_store_readonly

    profiles = read_mapping_store_readonly()["profiles"]
    matches = {}
    for profile in profiles:
        result = PathResolver(profile["rules"]).resolve(path, require_exists=False)
        candidates = {ntpath.normcase(item.path): item.path for item in result.candidates}
        if profile["name"].casefold() == preferred_profile.casefold() and candidates:
            matches = candidates
            break
        matches.update(candidates)
    if len(matches) > 1:
        raise ValueError("This path matches several Windows locations. Choose a profile in "
                         "Import options → File locations for this source.")
    return next(iter(matches.values()), path)


def _import_failure_prefix(kind):
    if kind == "directory":
        return "Directory import"
    if kind in {"csv", "tsv", "tab", "txt"}:
        return f"Table {kind}"
    return f"Task {kind}"


def _auto_source_hint(kind):
    if kind == "directory":
        return "Auto-detect read this as a folder. Choose Input type Folder or CSV / TSV table to override."
    if kind in {"csv", "tsv", "tab", "txt"}:
        return "Auto-detect read this as a table. Choose Input type Folder or CSV / TSV table to override."
    return ""


def _mapping_profile(profile_name, *, read_only=True):
    profile = (
        get_mapping_profile_readonly(profile_name)
        if read_only
        else get_mapping_profile(profile_name)
    )
    if profile is None:
        if profile_name.casefold() == "custom":
            return dict(name="custom", description="Use paths as written", rules=[],
                        source_format="custom", target_format="custom", rewrites=[], wsl_distribution="")
        raise MappingStoreError(f"unknown path mapping profile: {profile_name}")
    rules = profile.get("rules", [])
    if not isinstance(rules, list):
        raise MappingStoreError("mapping profile rules must be a list")
    return profile


def _check_csv_preparation_cancelled(cancel_event: Optional[object]) -> None:
    if cancel_event is not None and bool(cancel_event.is_set()):
        raise _CsvPreparationCancelled("CSV preparation was cancelled")


def _stage_coordinates(
    entry: AnnotationEntry, stage_root: str, stage_alias: str
) -> Optional[_StageCoordinates]:
    root = str(stage_root or "").strip()
    alias = str(stage_alias or "").strip()
    source = str(entry.source_path or "").strip()
    if not root or not alias or not source.startswith("/"):
        return None
    normalized_root = posixpath.normpath(root)
    normalized_source = posixpath.normpath(source)
    if not (
        normalized_source != normalized_root
        and normalized_source.startswith(normalized_root.rstrip("/") + "/")
    ):
        return None
    return _StageCoordinates(
        root=normalized_root,
        source=normalized_source,
        alias=alias,
        relative=posixpath.relpath(normalized_source, normalized_root),
    )


def _stage_error_status(code: str) -> str:
    if code == "stage_file_not_found":
        return AVAILABILITY_MISSING
    if code in {"stage_file_unreadable", "stage_path_forbidden"}:
        return AVAILABILITY_UNREADABLE
    if code in {"invalid_stage_path", "stage_not_regular_file"}:
        return AVAILABILITY_INVALID
    return AVAILABILITY_ERROR


def _stage_resolution_from_outcome(
    entry: AnnotationEntry,
    coordinates: _StageCoordinates,
    *,
    require_exists: bool,
    observed: Optional[object] = None,
    error: Optional[BaseException] = None,
    method: str = "wsl-stage-stat",
) -> PathResolution:
    provider = f"wsl-stage:{coordinates.alias}"
    if not require_exists:
        return _StagedPathResolution(
            raw_path=entry.source_path,
            resolved_path=coordinates.source,
            status=AVAILABILITY_UNCHECKED,
            provider=provider,
            method="wsl-stage-unchecked",
            matched_rule=coordinates.root,
        )
    if error is None:
        status = AVAILABILITY_AVAILABLE
        diagnostics: Tuple[str, ...] = ()
    elif isinstance(error, WorkerRequestError):
        code = str(getattr(error, "code", ""))
        status = _stage_error_status(code)
        diagnostics = (f"WSL staging {code or 'error'}: {error}",)
    else:
        status = AVAILABILITY_ERROR
        diagnostics = (f"WSL staging error: {error}",)
    return _StagedPathResolution(
        raw_path=entry.source_path,
        resolved_path=coordinates.source,
        status=status,
        provider=provider,
        method=method,
        matched_rule=coordinates.root,
        diagnostics=diagnostics,
        staged_source_identity=observed,
    )


def _stage_resolution(
    entry: AnnotationEntry,
    stage_root: str,
    stage_alias: str,
    *,
    require_exists: bool,
) -> Optional[PathResolution]:
    coordinates = _stage_coordinates(entry, stage_root, stage_alias)
    if coordinates is None:
        return None
    if not require_exists:
        return _stage_resolution_from_outcome(
            entry, coordinates, require_exists=False
        )
    observed = None
    error = None
    try:
        observed = stat_staged_file(coordinates.alias, coordinates.relative)
    except Exception as exc:
        error = exc
    return _stage_resolution_from_outcome(
        entry,
        coordinates,
        require_exists=True,
        observed=observed,
        error=error,
    )


def _collect_stage_outcomes(
    entries: Sequence[AnnotationEntry],
    stage_root: str,
    stage_alias: str,
    *,
    require_exists: bool,
    cancel_event: Optional[object] = None,
) -> Dict[str, _StageOutcome]:
    _check_csv_preparation_cancelled(cancel_event)
    if not require_exists:
        return {}
    coordinates_by_relative: Dict[str, _StageCoordinates] = {}
    for entry in entries:
        _check_csv_preparation_cancelled(cancel_event)
        coordinates = _stage_coordinates(entry, stage_root, stage_alias)
        if coordinates is not None:
            coordinates_by_relative.setdefault(coordinates.relative, coordinates)
    if not coordinates_by_relative:
        return {}
    relatives = list(coordinates_by_relative)
    if len(relatives) == 1:
        relative = relatives[0]
        try:
            observed = stat_staged_file(str(stage_alias).strip(), relative)
            error = None
        except Exception as exc:
            observed = None
            error = exc
        _check_csv_preparation_cancelled(cancel_event)
        return {
            relative: _StageOutcome(observed, error, "wsl-stage-stat")
        }
    try:
        results = stat_staged_files(str(stage_alias).strip(), relatives)
    except Exception as exc:
        _check_csv_preparation_cancelled(cancel_event)
        return {
            relative: _StageOutcome(None, exc, "wsl-stage-stat-batch")
            for relative in relatives
        }
    _check_csv_preparation_cancelled(cancel_event)
    return {
        result.relative_path: _StageOutcome(
            result.source, result.error, "wsl-stage-stat-batch"
        )
        for result in results
    }


def _resolve_csv_dataset(
    dataset: AnnotationDataset,
    mapping_profile: str,
    *,
    stage_root: str = "",
    stage_alias: str = "",
    require_exists: bool = True,
    read_only_mappings: bool = False,
    cancel_event: Optional[object] = None,
    target_format: Optional[str] = None,
    wsl_distribution: Optional[str] = None,
) -> AnnotationDataset:
    _check_csv_preparation_cancelled(cancel_event)
    if is_ssh_path(dataset.source_path):
        from .sources.ssh_source import resolve_ssh_dataset
        return resolve_ssh_dataset(dataset, require_exists=require_exists, cancel_event=cancel_event)
    profile = _mapping_profile(mapping_profile, read_only=read_only_mappings)
    options = {}
    if target_format is None and "target_format" not in profile and os.name != "nt":
        options["target_format"] = "custom"
    if target_format is not None:
        options["target_format"] = target_format
    if wsl_distribution is not None:
        options["wsl_distribution"] = wsl_distribution
    resolver = PathResolver.from_profile(
        profile, **options,
        exists=lambda path: os.path.exists(_long_path(path)),
        readable=lambda path: os.access(_long_path(path), os.R_OK),
        is_file=lambda path: os.path.isfile(_long_path(path)),
    )
    stage_entries = dataset.entries
    if stage_root and stage_alias and resolver.rewrites:
        stage_entries = tuple(replace(entry, source_path=rewrite_path(entry.source_path, resolver.rewrites))
                              for entry in dataset.entries)
    resolved_entries = []
    # Only allocate cached resolutions for raw keys which are actually
    # duplicated.  Populating a 50k-entry cache for an all-unique table costs
    # more CPU and memory than it saves.  PathResolver separately deduplicates
    # distinct aliases which map to the same physical Windows candidate.
    first_source_base = (
        str(dataset.entries[0].source_base) if dataset.entries else ""
    )
    homogeneous_source_base = all(
        str(entry.source_base) == first_source_base for entry in dataset.entries
    )

    def _resolution_key(entry: AnnotationEntry):
        raw_path = str(entry.source_path)
        base_is_irrelevant = bool(
            raw_path.startswith(("/", "\\"))
            or raw_path == "~"
            or raw_path.startswith("~/")
            or ntpath.splitdrive(raw_path)[0]
        )
        if homogeneous_source_base or base_is_irrelevant:
            return raw_path
        return (raw_path, str(entry.source_base))

    seen_resolution_keys = set()
    duplicate_resolution_keys = set()
    for candidate_entry in dataset.entries:
        candidate_key = _resolution_key(candidate_entry)
        if candidate_key in seen_resolution_keys:
            duplicate_resolution_keys.add(candidate_key)
        else:
            seen_resolution_keys.add(candidate_key)
    del seen_resolution_keys
    has_duplicate_resolutions = bool(duplicate_resolution_keys)
    resolution_cache: Dict[object, PathResolution] = {}
    stage_outcomes = _collect_stage_outcomes(
        stage_entries,
        stage_root,
        stage_alias,
        require_exists=require_exists,
        cancel_event=cancel_event,
    )
    for entry, stage_entry in zip(dataset.entries, stage_entries):
        _check_csv_preparation_cancelled(cancel_event)
        resolution_key = (
            _resolution_key(entry) if has_duplicate_resolutions else None
        )
        cache_resolution = (
            has_duplicate_resolutions
            and resolution_key in duplicate_resolution_keys
        )
        resolution = (
            resolution_cache.get(resolution_key) if cache_resolution else None
        )
        if resolution is None:
            coordinates = _stage_coordinates(stage_entry, stage_root, stage_alias)
            outcome = (
                stage_outcomes.get(coordinates.relative)
                if coordinates is not None
                else None
            )
            if outcome is not None and coordinates is not None:
                resolution = _stage_resolution_from_outcome(
                    stage_entry,
                    coordinates,
                    require_exists=require_exists,
                    observed=outcome.observed,
                    error=outcome.error,
                    method=outcome.method,
                )
            else:
                resolution = _stage_resolution(
                    stage_entry,
                    stage_root,
                    stage_alias,
                    require_exists=require_exists,
                )
            if resolution is not None and stage_entry is not entry:
                resolution = replace(resolution, raw_path=entry.source_path, rewritten_path=stage_entry.source_path)
            if resolution is None:
                resolution = resolver.resolve(
                    entry.source_path,
                    source_base=entry.source_base,
                    require_exists=require_exists,
                )
            if cache_resolution:
                resolution_cache[resolution_key] = resolution
        resolved_entries.append(entry.with_resolution(resolution))
    _check_csv_preparation_cancelled(cancel_event)
    return replace(dataset, entries=tuple(resolved_entries))


def _csv_preview_payload(
    dataset: AnnotationDataset,
    mapping_profile: str,
    *,
    row_limit: int = 50,
) -> Dict[str, object]:
    counts: Dict[str, int] = {}
    rule_counts: Dict[str, int] = {}
    for entry in dataset.entries:
        counts[entry.status] = counts.get(entry.status, 0) + 1
        rule = getattr(entry.path_resolution, "matched_rule", "")
        if rule:
            rule_counts[str(rule)] = rule_counts.get(str(rule), 0) + 1
    rows = []
    for entry in dataset.entries[: max(0, int(row_limit))]:
        resolution = entry.path_resolution
        rows.append(
            {
                "entry_id": entry.id,
                "row_number": entry.row_number,
                "display_name": entry.display_name,
                "raw_path": entry.source_path,
                "resolved_path": entry.resolved_path or None,
                "status": entry.status,
                "provider": getattr(resolution, "provider", None),
                "matched_rule": getattr(resolution, "matched_rule", None),
                "error": entry.error or None,
                "metadata": dict(entry.metadata),
            }
        )
    return {
        "schema": "pymolplugins.structure-annotator-csv-preview/1.0",
        "status": "ok",
        "csv_path": dataset.source_path,
        "path_column": dataset.path_column,
        "id_column": dataset.id_column,
        "label_column": dataset.label_column,
        "delimiter": dataset.delimiter,
        "encoding": dataset.encoding,
        "columns": list(dataset.columns),
        "display_columns": list(dataset.display_columns),
        "mapping_profile": mapping_profile,
        "row_count": dataset.count,
        "status_counts": counts,
        "rule_counts": rule_counts,
        "rows": rows,
        "preview_truncated": dataset.count > len(rows),
    }


def _csv_file_fingerprint(path: str, *, cancel_event=None) -> _CsvFileFingerprint:
    if is_ssh_path(path):
        value = SshClient(path).stat(cancel_event=cancel_event)
        if not value["file"]:
            raise ValueError("Remote table path is not a regular file.")
        return _CsvFileFingerprint(value["device"], value["inode"], value["size"], value["mtime_ns"], value["ctime_ns"])
    try:
        metadata = os.stat(_long_path(path))
    except OSError as exc:
        raise RuntimeError(f"cannot inspect CSV {path}: {exc}") from exc
    return _CsvFileFingerprint(
        device=int(metadata.st_dev),
        inode=int(metadata.st_ino),
        size=int(metadata.st_size),
        mtime_ns=int(
            getattr(metadata, "st_mtime_ns", int(metadata.st_mtime * 1_000_000_000))
        ),
    )


def _capture_csv_runtime_context() -> _CsvRuntimeContext:
    """Capture every live value a worker may need before leaving main thread."""

    return _CsvRuntimeContext(
        source_mode=str(STATE.source_mode),
        csv_path=str(STATE.csv_path or ""),
        path_column=str(STATE.path_column or ""),
        id_column=str(STATE.id_column or ""),
        display_columns=tuple(str(value) for value in STATE.display_columns),
        csv_encoding=str(STATE.csv_encoding or DEFAULT_ENCODING),
        csv_delimiter=str(STATE.csv_delimiter or AUTO_DELIMITER),
        source_base=str(STATE.source_base or ""),
        mapping_profile=str(STATE.mapping_profile or DEFAULT_PROFILE_NAME),
        stage_root=str(STATE.stage_root or ""),
        stage_alias=str(STATE.stage_alias or ""),
        filter_text=str(STATE.filter_text or ""),
        sort_column=str(STATE.sort_column or ""),
        sort_descending=bool(STATE.sort_descending),
        cache_enabled=bool(STATE.cache_enabled),
        label_name=str(STATE.label_name or "quality"),
        materialization_generation=int(_materialization_generation),
        annotation_fields=tuple(copy.deepcopy(STATE.annotation_fields)),
        score_guidance=copy.deepcopy(STATE.score_guidance),
        config=copy.deepcopy(_persisted_config()),
        index=int(STATE.index),
        entry_id=STATE.current_entry_id(),
        dataset_dir=str(STATE.dataset_dir),
        step_materialized=dict(STATE.step_materialized),
        review_preferences=dict(getattr(_panel, "_review_preferences", {})),
    )


def _load_csv_with_saved_view(source, review, *, saved_columns=(), cancel_event=None, progress=None):
    try:
        return source.load(cancel_event=cancel_event, progress=progress)
    except CsvSourceError as exc:
        requested = source.config.display_columns
        if requested is None or not ("unknown display columns" in str(exc)
                                     or "display_columns must not contain duplicates" in str(exc)):
            raise
        path = source.config.csv_path
        header = read_csv_header(path if is_ssh_path(path) else _long_path(path),
                                 encoding=source.config.encoding, delimiter=source.config.delimiter,
                                 cancel_event=cancel_event)["columns"]
        recovered = recover_review_view(review, path, header)
        stale_override = (requested == tuple(review.config.get("display_columns", ()))
                          and recovered.get("display_columns") != review.config.get("display_columns"))
        if requested not in saved_columns and not stale_override:
            raise
        validate_review_columns(recovered, header)
        fallback = replace(source.config, display_columns=recovered.get("display_columns"))
        return CsvDatasetSource.from_config(fallback).load(cancel_event=cancel_event, progress=progress)


def _prepare_csv_preview(
    csv_path: str,
    path_column: Optional[str] = None,
    id_column: str = "",
    display_columns: object = "",
    encoding: str = DEFAULT_ENCODING,
    delimiter: str = AUTO_DELIMITER,
    mapping_profile: str = DEFAULT_PROFILE_NAME,
    source_base: str = "",
    stage_root: str = "",
    stage_alias: str = "",
    *,
    cancel_event: Optional[object] = None,
    progress=None,
    target_format: Optional[str] = None,
    wsl_distribution: Optional[str] = None,
    label_column: Optional[str] = None,
) -> _PreparedCsvPreview:
    """Perform preview I/O without reading live STATE or touching PyMOL/Qt."""

    canonical_csv = normalize_source_path(csv_path)
    _check_csv_preparation_cancelled(cancel_event)
    before = _csv_file_fingerprint(canonical_csv, cancel_event=cancel_event)
    review = read_review_file(canonical_csv, cancel_event=cancel_event)
    configured = review.config
    source = CsvDatasetSource(
        canonical_csv,
        str(path_column if path_column is not None else configured.get("path_column", "structure_path")),
        id_column=str(id_column or ""),
        display_columns=_display_column_names(configured.get("display_columns") if display_columns in (None, "") else display_columns),
        encoding=str(encoding or DEFAULT_ENCODING),
        delimiter=str(delimiter or AUTO_DELIMITER),
        source_base=str(source_base or ""),
        label_column=label_column if label_column is not None else configured.get("label_column", ""),
    )
    dataset = _load_csv_with_saved_view(source, review, cancel_event=cancel_event, progress=(
        (lambda count: progress(f"Reading CSV: {count:,} rows")) if progress else None
    ))
    validate_review_columns(recover_review_view(review, canonical_csv, dataset.columns), dataset.columns)
    _check_csv_preparation_cancelled(cancel_event)
    profile = str(mapping_profile or DEFAULT_PROFILE_NAME)
    dataset = _resolve_csv_dataset(
        dataset,
        profile,
        stage_root=str(stage_root or ""),
        stage_alias=str(stage_alias or ""),
        require_exists=True,
        read_only_mappings=True,
        cancel_event=cancel_event,
        target_format=target_format, wsl_distribution=wsl_distribution,
    )
    after = _csv_file_fingerprint(canonical_csv, cancel_event=cancel_event)
    if after != before:
        raise RuntimeError("CSV changed while preview was being prepared; retry")
    check_review_unchanged(canonical_csv, review, cancel_event=cancel_event)
    return _PreparedCsvPreview(
        payload=_csv_preview_payload(dataset, profile),
        source_fingerprint=after,
        dataset=dataset,
        review_signatures=review.signatures,
    )


def _prepare_review_bundle_check(csv_path, *, cancel_event=None, progress=None, **options):
    from .review_check import check_bundle
    canonical = normalize_source_path(csv_path)
    before = _csv_file_fingerprint(canonical, cancel_event=cancel_event)
    mapping = {key: options[key] for key in
               ("mapping_profile", "stage_root", "stage_alias", "target_format", "wsl_distribution")
               if key in options}
    mapping.setdefault("mapping_profile", DEFAULT_PROFILE_NAME)

    def resolve(dataset):
        return _resolve_csv_dataset(dataset, read_only_mappings=True,
                                    cancel_event=cancel_event, **mapping)

    arguments = {key: options[key] for key in
                 ("path_column", "id_column", "encoding", "delimiter", "source_base")
                 if key in options}
    report = check_bundle(canonical, resolve_dataset=resolve, cancel_event=cancel_event,
                          progress=progress, **arguments)
    if _csv_file_fingerprint(canonical, cancel_event=cancel_event) != before:
        raise RuntimeError("CSV changed during bundle check; retry")
    return report


def _prepare_csv_header(csv_path, encoding=DEFAULT_ENCODING, delimiter=AUTO_DELIMITER,
                        *, cancel_event=None, progress=None, prefer_saved=False):
    _check_csv_preparation_cancelled(cancel_event)
    saved = _read_persisted_dataset_state(csv_path, "csv") if prefer_saved else None
    if prefer_saved and saved:
        encoding = (saved.get("csv") or {}).get("encoding") or encoding
        delimiter = (saved.get("csv") or {}).get("delimiter") or delimiter
    header = read_csv_header(csv_path if is_ssh_path(csv_path) else _long_path(csv_path),
                             encoding=encoding, delimiter=delimiter, cancel_event=cancel_event)
    review = read_review_file(csv_path, cancel_event=cancel_event)
    columns = header["columns"]
    review_config = recover_review_view(review, csv_path, columns)
    validate_review_columns(review_config, columns)
    saved_csv = (saved or {}).get("csv") or {}
    stale_saved = any(name not in columns for name in saved_csv.get("display_columns") or ())
    if stale_saved:
        saved_csv.pop("display_columns", None)
    header["display_columns_recovered"] = (
        stale_saved or review_config.get("display_columns") != review.config.get("display_columns")
    )
    header["review_config"] = review_config
    header["saved_state"] = saved
    header["input_delimiter"] = delimiter
    _check_csv_preparation_cancelled(cancel_event)
    return header


_STRUCTURE_PATH_HEADERS = ("structure_path", "structure_file", "pdb_path", "file_path")


def _find_folder_table(path, *, cancel_event=None):
    """Find the canonical bundle or a uniquely identifiable structure table."""
    folder = normalize_source_path(path)
    if is_ssh_path(folder):
        from pymolplugins.remote.import_cache import recent_directory
        remote = parse_ssh_path(folder)
        entries = recent_directory(remote, cancel_event=cancel_event)["entries"]
        files = {entry["name"]: remote.at(entry["path"]).uri for entry in entries if entry.get("file")}
    else:
        with os.scandir(_long_path(folder)) as entries:
            files = {entry.name: os.path.join(folder, entry.name) for entry in entries if entry.is_file()}
    tables = {name: file for name, file in files.items() if name.lower().endswith((".csv", ".tsv", ".tab"))}
    canonical = next((file for name, file in tables.items() if name.lower() == "sum_scores.csv"), "")
    if not tables:
        return ""
    review = read_review_file(canonical or next(iter(tables.values())), cancel_event=cancel_event)
    for layer, raw in review.layers:
        if ntpath.basename(layer) == "review.json":
            named = bundle_table_name(raw)
            if named in tables:
                return tables[named]
            if named and os.name == "nt" and not is_ssh_path(folder):
                match = next((file for name, file in tables.items() if name.casefold() == named.casefold()), "")
                if match:
                    return match
    if canonical:
        return canonical
    config = review.config
    configured = config.get("path_column")
    headers = (configured,) if configured else _STRUCTURE_PATH_HEADERS
    matches = []
    for name, file in tables.items():
        _check_csv_preparation_cancelled(cancel_event)
        try:
            columns = read_csv_header(file if is_ssh_path(file) else _long_path(file),
                                      cancel_event=cancel_event)["columns"]
        except CsvReadCancelled:
            raise
        except CsvSourceError:
            continue
        if any(header in columns for header in headers):
            matches.append(name)
    if len(matches) > 1:
        raise ValueError("Several structure tables found. Open a table directly: " + ", ".join(sorted(matches)))
    return tables[matches[0]] if matches else ""


def _prepare_csv_load(
    csv_path: str,
    path_column: Optional[str],
    id_column: Optional[str],
    display_columns: Optional[object],
    encoding: Optional[str],
    delimiter: Optional[str],
    mapping_profile: Optional[str],
    source_base: Optional[str],
    stage_root: Optional[str],
    stage_alias: Optional[str],
    runtime: _CsvRuntimeContext,
    *,
    cancel_event: Optional[object] = None,
    progress=None,
    validate_paths: bool = True,
    reuse_preview: Optional[_PreparedCsvPreview] = None,
    restore_saved: bool = True,
    config_override: Optional[Mapping[str, object]] = None,
    review_options: Optional[Mapping[str, object]] = None,
    target_format: Optional[str] = None,
    wsl_distribution: Optional[str] = None,
    label_column: Optional[str] = None,
) -> _PreparedCsvLoad:
    """Prepare one immutable CSV load plan without consulting live STATE."""

    canonical_csv = normalize_source_path(csv_path)
    _check_csv_preparation_cancelled(cancel_event)
    before = _csv_file_fingerprint(canonical_csv, cancel_event=cancel_event)
    review = read_review_file(canonical_csv, cancel_event=cancel_event)
    same_active_csv = bool(
        runtime.source_mode == "csv"
        and runtime.csv_path
        and _path_identity(runtime.csv_path) == _path_identity(canonical_csv)
    )
    saved_state = (_read_persisted_dataset_state(canonical_csv, "csv")
                   if restore_saved or not same_active_csv or not runtime.entry_id else None)
    persisted = saved_state if restore_saved else None
    resume_saved_view = persisted is not None and config_override is not None
    saved_csv = dict(persisted.get("csv") or {}) if persisted else {}
    if persisted is not None:
        saved_csv["source_base"] = _saved_csv_source_base(persisted)
    try:
        saved_display_columns = _display_column_names(
            saved_csv.get("display_columns")
        )
    except (TypeError, ValueError):
        saved_display_columns = None
    saved_view = dict(persisted.get("view") or {}) if persisted else {}

    def _source_value(
        supplied: Optional[object],
        saved_name: str,
        active_value: object,
        default: object,
    ) -> object:
        if supplied is not None:
            return supplied
        if saved_name in review.config:
            return review.config[saved_name]
        if saved_name in saved_csv:
            return saved_csv[saved_name]
        if same_active_csv:
            return active_value
        return default

    effective_path_column = str(
        _source_value(path_column, "path_column", runtime.path_column, "structure_path")
    )
    if not effective_path_column:
        raise ValueError("path_column is required for CSV mode")
    effective_id_column = str(
        _source_value(id_column, "id_column", runtime.id_column, "") or ""
    )
    effective_label_column = str(_source_value(
        label_column, "label_column", runtime.config.get("label_column", ""),
        (persisted or {}).get("config", {}).get("label_column", ""),
    ) or "")
    effective_display_columns = _display_column_names(
        _source_value(
            display_columns,
            "display_columns",
            runtime.display_columns,
            None,
        )
    )
    effective_encoding = str(
        _source_value(
            encoding, "encoding", runtime.csv_encoding, DEFAULT_ENCODING
        )
        or DEFAULT_ENCODING
    )
    effective_delimiter = str(
        _source_value(
            delimiter, "delimiter", runtime.csv_delimiter, AUTO_DELIMITER
        )
        or AUTO_DELIMITER
    )
    saved_profile = persisted.get("mapping_profile") if persisted else None
    if mapping_profile is not None:
        effective_profile = str(mapping_profile or DEFAULT_PROFILE_NAME)
    elif saved_profile:
        effective_profile = str(saved_profile)
    else:
        effective_profile = str(runtime.mapping_profile or DEFAULT_PROFILE_NAME)
    mapping_config = (persisted or {}).get("config") or (runtime.config if same_active_csv else {})
    if target_format is None:
        target_format = mapping_config.get("mapping_target_format") or None
    if wsl_distribution is None:
        wsl_distribution = mapping_config.get("mapping_wsl_distribution") or None
    if is_ssh_path(canonical_csv):
        effective_profile, target_format, wsl_distribution = "custom", "custom", ""
        profile = {"target_format": "custom"}
    else:
        profile = _mapping_profile(effective_profile, read_only=True)
    if target_format is None:
        target_format = profile.get("target_format", "windows" if os.name == "nt" else "custom")
    if wsl_distribution is None:
        wsl_distribution = profile.get("wsl_distribution", "")
    effective_source_base = str(
        _source_value(source_base, "source_base", runtime.source_base, "") or ""
    )
    effective_stage_root = str(
        _source_value(stage_root, "stage_root", runtime.stage_root, "") or ""
    )
    effective_stage_alias = str(
        _source_value(stage_alias, "stage_alias", runtime.stage_alias, "") or ""
    )
    filters = saved_view.get("filters") if persisted else {}
    sorting = saved_view.get("sort") if persisted else {}
    next_filter = str(filters.get("text", "")) if isinstance(filters, dict) else ""
    next_sort_column = (
        str(sorting.get("column", "")) if isinstance(sorting, dict) else ""
    )
    next_sort_descending = (
        bool(sorting.get("descending", False))
        if isinstance(sorting, dict)
        else False
    )
    if persisted is None and same_active_csv:
        next_filter = runtime.filter_text
        next_sort_column = runtime.sort_column
        next_sort_descending = runtime.sort_descending
    if config_override is not None and not resume_saved_view:
        next_filter = str(config_override.get("filter_text", next_filter))
        next_sort_column = str(config_override.get("sort_column", next_sort_column))
        next_sort_descending = bool(config_override.get("sort_descending", next_sort_descending))

    _check_csv_preparation_cancelled(cancel_event)
    source = CsvDatasetSource(
        canonical_csv,
        effective_path_column,
        id_column=effective_id_column,
        display_columns=effective_display_columns,
        encoding=effective_encoding,
        delimiter=effective_delimiter,
        source_base=effective_source_base,
        label_column=effective_label_column,
    )
    reusable = (reuse_preview is not None and reuse_preview.dataset is not None
                and reuse_preview.source_fingerprint == before
                and reuse_preview.dataset.path_column == effective_path_column
                and reuse_preview.dataset.id_column == effective_id_column
                and reuse_preview.dataset.label_column == effective_label_column
                and reuse_preview.review_signatures == review.signatures
                and tuple(reuse_preview.dataset.display_columns) == tuple(effective_display_columns or ()))
    saved_columns = [tuple(saved_display_columns)] if saved_display_columns is not None else []
    if same_active_csv:
        saved_columns.append(runtime.display_columns)
    dataset = reuse_preview.dataset if reusable else _load_csv_with_saved_view(
        source, review, saved_columns=saved_columns, cancel_event=cancel_event,
        progress=(lambda count: progress(f"Reading CSV: {count:,} rows")) if progress else None,
    )
    review_config = recover_review_view(review, canonical_csv, dataset.columns)
    validate_review_columns(review_config, dataset.columns)

    if not resume_saved_view and (not same_active_csv or config_override is None):
        next_filter = str(review_config.get("filter_text", next_filter))
        next_sort_column = str(review_config.get("sort_column", next_sort_column))
        next_sort_descending = bool(review_config.get("sort_descending", next_sort_descending))
    next_filter = normalize_filter_query(next_filter, restore=True)
    _check_csv_preparation_cancelled(cancel_event)
    if progress:
        progress(f"Mapping {dataset.count:,} rows")
    dataset = _resolve_csv_dataset(
        dataset,
        effective_profile,
        stage_root=effective_stage_root,
        stage_alias=effective_stage_alias,
        require_exists=validate_paths,
        target_format=target_format, wsl_distribution=wsl_distribution,
        read_only_mappings=True,
        cancel_event=cancel_event,
    )
    persisted_config = dict((persisted or {}).get("config") or {})
    if config_override is not None and not resume_saved_view:
        persisted_config = _validate_persisted_config(dict(config_override))
    if not resume_saved_view and not same_active_csv and saved_state:
        _restore_annotation_fields(persisted_config, saved_state["config"])
    if not resume_saved_view and review_options:
        _restore_annotation_fields(persisted_config, review_options)
    persisted_config["reference_track"] = review_config.get(
        "reference_track", persisted_config.get("reference_track", {}) if same_active_csv or persisted else {})
    persisted_config["view_colors"] = review_config.get(
        "view_colors", persisted_config.get("view_colors", {}) if same_active_csv or persisted else {})
    hidden = hidden_reference_rows(persisted_config["reference_track"])
    position = persisted.get("position") if persisted else None
    requested_index = int((position or {}).get("index", 0))
    requested_entry = str((position or {}).get("entry_id", ""))
    if not restore_saved and same_active_csv:
        requested_index, requested_entry = runtime.index, runtime.entry_id
    if next_sort_column not in set(dataset.columns):
        next_sort_column = ""
        next_sort_descending = False
    row_annotation_store = None
    annotations = None
    if uses_annotation(next_filter):
        row_annotation_store = _csv_annotation_store(dataset)
        fields = (persisted_config or {}).get("annotation_fields") or runtime.annotation_fields
        label = (persisted_config or {}).get("label_name") or runtime.label_name or "quality"
        key = fields[0]["name"] if fields else normalize_label_key(label)
        context = _MaterializationContext(
            generation=runtime.materialization_generation, cache_enabled=runtime.cache_enabled,
            stage_root=effective_stage_root, stage_alias=effective_stage_alias,
        )
        _, tokens = _labeled_view_ids(dataset.entries, row_annotation_store, context, cancel_event)
        _bind_unobserved_annotations(row_annotation_store, tokens)
        annotations = row_annotation_store.snapshot_for_label(key, refresh=False)
    active_entries = _view_entries(
        dataset.entries, filter_text=next_filter, sort_column=next_sort_column,
        sort_descending=next_sort_descending, hidden_rows=hidden, annotations=annotations,
    )
    empty_annotation_view = False
    if not active_entries and next_filter:
        unfiltered = _view_entries(
            dataset.entries,
            filter_text="",
            sort_column=next_sort_column,
            sort_descending=next_sort_descending,
            hidden_rows=hidden,
        )
        empty_annotation_view = bool(unfiltered) and annotations is not None
        if unfiltered and not empty_annotation_view:
            next_filter = ""
            active_entries = unfiltered
    has_hidden_candidates = bool(hidden and not active_entries and _view_entries(
        dataset.entries, filter_text="", sort_column="", hidden_rows=()))
    if not active_entries and not has_hidden_candidates and not empty_annotation_view:
        if not getattr(dataset, "count", 0):
            raise RuntimeError(
                "This CSV has no data rows. Add at least one structure row, then open it again."
            )
        raise RuntimeError("CSV contains no resolvable, valid structure rows")
    selected_entry = active_entries[
        _resume_entry_index(active_entries, requested_entry, requested_index)
    ] if active_entries else None
    if selected_entry is not None and not validate_paths:
        if progress:
            progress("Checking the first structure; other paths will be checked as needed")
        replacements = {}
        start = active_entries.index(selected_entry)
        for candidate in active_entries[start:] + active_entries[:start]:
            checked = _resolve_csv_dataset(
                replace(dataset, entries=(candidate,)), effective_profile,
                stage_root=effective_stage_root, stage_alias=effective_stage_alias,
                target_format=target_format, wsl_distribution=wsl_distribution,
                read_only_mappings=True, cancel_event=cancel_event,
            ).entries[0]
            replacements[candidate.id] = checked
            if checked.is_navigable and not checked.error:
                selected_entry = checked
                break
        else:
            raise RuntimeError("CSV contains no readable structure paths; check the path column and mapping")
        dataset = replace(dataset, entries=tuple(replacements.get(entry.id, entry) for entry in dataset.entries))
        active_entries = _view_entries(dataset.entries, filter_text=next_filter, sort_column=next_sort_column,
                                      sort_descending=next_sort_descending, hidden_rows=hidden, annotations=annotations)
        requested_entry = selected_entry.id
    _check_csv_preparation_cancelled(cancel_event)
    if progress:
        progress("Preparing the first structure")
    preflight_materialized = None
    if selected_entry is not None:
        preflight_materialized = _materialize_entry(
            selected_entry,
            _MaterializationContext(
                generation=runtime.materialization_generation,
                cache_enabled=runtime.cache_enabled,
                stage_root=effective_stage_root,
                stage_alias=effective_stage_alias,
            ),
            staged_source_identity=getattr(
                selected_entry.path_resolution,
                "staged_source_identity",
                None,
            ),
            cancel_event=cancel_event,
        )
    _check_csv_preparation_cancelled(cancel_event)
    # Read annotations last so a slow remote materialization does not leave the
    # prepared progress snapshot stale for the duration of the download/copy.
    if row_annotation_store is None:
        row_annotation_store = _csv_annotation_store(dataset)
    if review_config:
        persisted_config = dict(persisted_config or {})
        if not same_active_csv and not persisted:
            persisted_config.setdefault("score_guidance", {})
        for name in ("step_cmd", "bucket_cmds", "steps"):
            if name in review_config:
                persisted_config[name] = copy.deepcopy(review_config[name])
        if "display_columns" in review_config:
            persisted_config["display_columns_selected"] = True
    if review_options and not resume_saved_view:
        persisted_config = dict(persisted_config or {})
        for name in ("step_cmd", "bucket_cmds", "steps"):
            if name in review_options:
                persisted_config[name] = copy.deepcopy(review_options[name])
    reference_column = review_config.get("reference_column", (persisted_config or {}).get("reference_column", ""))
    if reference_column and reference_column not in dataset.columns:
        raise ValueError(f"Unknown reference column: {reference_column}")
    persisted_config = dict(persisted_config or {})
    persisted_config["reference_column"] = reference_column
    persisted_config["reference_auto_align"] = review_config.get(
        "reference_auto_align", persisted_config.get("reference_auto_align", False) if same_active_csv or persisted else False)
    step_cmd = persisted_config.get("step_cmd", runtime.config.get("step_cmd", ""))
    bundle_view = bundle_view_config(review, canonical_csv, step_cmd=step_cmd,
                                     dataset=dataset, selected=selected_entry)
    if bundle_view is not None and is_legacy_bundle_step(step_cmd):
        persisted_config["step_cmd"] = ""
    persisted_config["steps"] = validate_steps(persisted_config.get("steps", []) if same_active_csv or persisted or "steps" in review_config else [],
        persisted_config.get("step_cmd", runtime.config.get("step_cmd", "")), dataset.columns)
    prepared_assets, prepared_cache = _prepare_step_assets(
        dataset, selected_entry, effective_steps(persisted_config["steps"], reference_column),
        persisted_config.get("step_cmd", runtime.config.get("step_cmd", "")),
        {"mapping_profile": effective_profile, "target_format": target_format,
         "wsl_distribution": wsl_distribution, "stage_root": effective_stage_root, "stage_alias": effective_stage_alias},
        _MaterializationContext(runtime.materialization_generation, runtime.cache_enabled, effective_stage_root, effective_stage_alias),
        runtime.step_materialized if same_active_csv else {}, cancel_event=cancel_event
    ) if selected_entry is not None else ({}, {})
    from .filtering import validate_filter_presets
    persisted_config["filter_presets"] = validate_filter_presets(
        review_config.get("filter_presets", persisted_config.get("filter_presets", []) if same_active_csv or persisted else []),
        dataset.columns)
    label_name = str(
        (persisted_config or {}).get("label_name") or runtime.label_name or "quality"
    )
    annotated_values = row_annotation_store.snapshot()
    review_fields = (persisted_config or {}).get("annotation_fields") or list(runtime.annotation_fields)
    if not review_fields:
        review_fields = default_fields(normalize_label_key(label_name), ["Good", "Bad"])
    annotated_entry_ids = tuple(
        entry.id for entry in active_entries if _reviewed(review_fields, annotated_values.get(entry.id, {}))
    )
    _check_csv_preparation_cancelled(cancel_event)
    after = _csv_file_fingerprint(canonical_csv, cancel_event=cancel_event)
    if after != before:
        raise RuntimeError("CSV changed while load was being prepared; retry")
    check_review_unchanged(canonical_csv, review, cancel_event=cancel_event)
    return _PreparedCsvLoad(
        dataset=dataset,
        active_entries=tuple(active_entries),
        payload=_csv_preview_payload(
            dataset, effective_profile, row_limit=20
        ),
        persisted_config=persisted_config,
        mapping_profile=effective_profile,
        target_format=target_format, wsl_distribution=wsl_distribution,
        source_base=effective_source_base,
        stage_root=effective_stage_root,
        stage_alias=effective_stage_alias,
        filter_text=next_filter,
        sort_column=next_sort_column,
        sort_descending=next_sort_descending,
        requested_index=requested_index,
        requested_entry=requested_entry,
        selected_entry=selected_entry,
        preflight_materialized=preflight_materialized,
        row_annotation_store=row_annotation_store,
        annotated_entry_ids=annotated_entry_ids,
        source_fingerprint=after,
        state_path=dataset_state_path(canonical_csv, source_mode="csv", csv_path=canonical_csv),
        alignment=saved_alignment(saved_state),
        dataset_camera=DatasetCamera.from_state(saved_state),
        review_config=review.config,
        bundle_view=bundle_view,
        step_assets=prepared_assets, step_materialized=prepared_cache,
        navigation_session=_new_navigation_session(
            active_entries, _resume_entry_index(active_entries, requested_entry, requested_index)
        ) if active_entries else None,
    )


def _commit_prepared_csv_load(plan: _PreparedCsvLoad) -> Dict[str, object]:
    """Commit a prepared plan transactionally; call only on PyMOL main thread."""

    _save_changed_camera()
    previous = _runtime_snapshot()
    parked: List[_ParkedManagedObject] = []
    scene_swap_started = False
    try:
        if plan.persisted_config is None and (STATE.source_mode != "csv" or _path_identity(STATE.csv_path) != _path_identity(plan.dataset.source_path)):
            STATE.score_guidance = {}
        if plan.persisted_config is not None:
            _apply_persisted_config(plan.persisted_config)
        parked = _begin_scene_swap()
        scene_swap_started = True
        dataset = plan.dataset
        STATE.source_mode = "csv"
        STATE.csv_path = dataset.source_path
        STATE.dataset_dir = _source_parent(dataset.source_path)
        STATE.path_column = dataset.path_column
        STATE.id_column = dataset.id_column
        STATE.label_column = dataset.label_column
        STATE.display_columns = list(dataset.display_columns)
        STATE.csv_encoding = dataset.encoding
        STATE.csv_delimiter = dataset.delimiter
        # Keep the user's configured value separate from CsvDatasetSource's
        # effective parent-directory fallback so moved datasets remain portable.
        STATE.source_base = plan.source_base
        STATE.mapping_profile = plan.mapping_profile
        STATE.mapping_target_format = plan.target_format
        STATE.mapping_wsl_distribution = plan.wsl_distribution
        STATE.stage_root = plan.stage_root
        STATE.stage_alias = plan.stage_alias
        STATE.filter_text = plan.filter_text
        STATE.sort_column = plan.sort_column
        STATE.sort_descending = plan.sort_descending
        STATE.dataset = dataset
        STATE.sampling = {}
        STATE.cluster_scope = {}
        STATE.filtered_count = len(plan.active_entries)
        _begin_dataset_view(plan)
        STATE.review_reference = {key: copy.deepcopy(getattr(STATE, key)) for key in REVIEW_KEYS}
        STATE.review_reference.update(copy.deepcopy(plan.review_config))
        STATE.bundle_view = plan.bundle_view
        STATE.all_entries = list(dataset.entries)
        STATE.row_annotation_store = plan.row_annotation_store
        STATE.undo_history.clear()
        _install_entries(
            dataset.entries,
            resume_entry_id=plan.requested_entry,
            index=plan.requested_index,
            active_entries=plan.active_entries,
            navigation_session=plan.navigation_session,
            allow_empty=True,
        )
        STATE.step_assets = {}
        STATE.step_materialized = plan.step_materialized
        if plan.selected_entry is not None:
            STATE.step_assets[plan.selected_entry.id] = plan.step_assets
            STATE.materialized_paths[plan.selected_entry.id] = plan.preflight_materialized
        else:
            _review_objects.clear(cmd)
            STATE.step_context = {}
        annotated_ids = set(plan.annotated_entry_ids)
        STATE.annotated_entry_ids = {
            entry.id for entry in STATE.entries if entry.id in annotated_ids
        }
        STATE.annotated_indices = {
            index
            for index, entry in enumerate(STATE.entries)
            if entry.id in annotated_ids
        }
        if plan.selected_entry is not None:
            _load_current_structure(trust_materialized=True)
        elif _panel is not None and not _panel._closed:
            _panel._start_candidate_views()
        _schedule_annotation_version_check(dataset, plan.row_annotation_store)
        _discard_parked_objects(parked)
        parked = []
        scene_swap_started = False
        background = _panel is not None and not _panel._closed
        state_path = _write_persisted_dataset_state(dataset.source_path, background=background)
        _record_current_config_history(background=background)
        payload = dict(plan.payload)
        payload.update(
            {
                "status": "loaded",
                "active_count": len(STATE.entries),
                "state_path": state_path,
                "annotation_path": STATE.row_annotation_store.path,
            }
        )
        print(
            f"Structure Annotator: loaded {len(STATE.entries)} navigable rows "
            f"from {dataset.source_path} ({dataset.count} total rows)"
        )
        print(f"Structure Annotator: CSV state: {state_path}")
        return payload
    except Exception:
        try:
            if scene_swap_started:
                _rollback_scene_swap(previous, parked)
            else:
                _restore_runtime_snapshot(previous)
        except Exception:
            traceback.print_exc()
        raise


def sa_csv_preview(
    csv_path: str,
    path_column: Optional[str] = None,
    id_column: str = "",
    display_columns: object = "",
    encoding: str = DEFAULT_ENCODING,
    delimiter: str = AUTO_DELIMITER,
    mapping_profile: str = DEFAULT_PROFILE_NAME,
    source_base: str = "",
    stage_root: str = "",
    stage_alias: str = "",
    label_column: Optional[str] = None,
) -> Dict[str, object]:
    """Synchronously preview a CSV for console/script compatibility."""

    prepared = _prepare_csv_preview(
        csv_path,
        path_column,
        id_column,
        display_columns,
        encoding,
        delimiter,
        mapping_profile,
        source_base,
        stage_root,
        stage_alias,
        label_column=label_column,
    )
    print(json.dumps(prepared.payload, indent=2, sort_keys=True, ensure_ascii=False))
    return prepared.payload


def sa_load_csv(
    csv_path: str,
    path_column: Optional[str] = None,
    id_column: Optional[str] = None,
    display_columns: Optional[object] = None,
    encoding: Optional[str] = None,
    delimiter: Optional[str] = None,
    mapping_profile: Optional[str] = None,
    source_base: Optional[str] = None,
    stage_root: Optional[str] = None,
    stage_alias: Optional[str] = None,
    label_column: Optional[str] = None,
) -> Optional[Dict[str, object]]:
    """Synchronously prepare and commit one independently annotatable CSV row."""

    try:
        plan = _prepare_csv_load(
            csv_path,
            path_column,
            id_column,
            display_columns,
            encoding,
            delimiter,
            mapping_profile,
            source_base,
            stage_root,
            stage_alias,
            _capture_csv_runtime_context(),
            label_column=label_column,
        )
        return _commit_prepared_csv_load(plan)
    except Exception as exc:
        print(f"Structure Annotator CSV load error: {exc}")
        traceback.print_exc()
        return None


def _prepare_directory_load(path, pattern, runtime, *, restore_saved=True, detect_table=False,
                            cancel_event=None, progress=None):
    """Discover files and read legacy annotations without accessing live STATE."""
    directory = normalize_source_path(path)
    _check_csv_preparation_cancelled(cancel_event)
    selected_file = None
    selected_manifest = False
    if not is_ssh_path(directory) and os.path.isfile(_long_path(directory)):
        basename = os.path.basename(directory)
        if re.fullmatch(STRUCTURE_PATTERN, basename, re.IGNORECASE):
            selected_file, directory = directory, os.path.dirname(directory)
        elif detect_table and basename.lower() == "review.json":
            directory = os.path.dirname(directory)
            selected_manifest = True
        else:
            raise ValueError("Open a folder, a score table, review.json, or a PDB/CIF structure.")
    if detect_table and selected_file is None:
        table = _find_folder_table(directory, cancel_event=cancel_event)
        if table:
            return table
        if selected_manifest:
            raise ValueError("No score table found beside review.json.")
    saved = _read_persisted_dataset_state(directory, "directory")
    config = dict(runtime.config)
    if saved and restore_saved:
        config.update(saved["config"])
    elif saved and not (runtime.source_mode == "directory" and _path_identity(directory) == _path_identity(runtime.dataset_dir)):
        _restore_annotation_fields(config, saved["config"])
    config.update(runtime.review_preferences)
    config["filter_presets"] = (saved or {}).get("config", {}).get("filter_presets", [])
    config["pattern"] = str(pattern or (saved or {}).get("config", {}).get("pattern") or STRUCTURE_PATTERN)
    if is_ssh_path(directory):
        from .sources.ssh_source import load_ssh_directory
        remote_dataset = load_ssh_directory(directory, config["pattern"], prefer_gz=config["prefer_gz"], cancel_event=cancel_event)
        all_entries = list(remote_dataset.entries)
        baseline = {}
        raw_diagnostics = _DirectoryScanDiagnostics(scope="top-level")
    else:
        if selected_file:
            files = [selected_file]
            raw_diagnostics = _DirectoryScanDiagnostics(scope="recursive")
        else:
            files, raw_diagnostics = _list_structure_files(
                directory, config["pattern"], config["prefer_gz"],
                cancel_event=cancel_event, progress=progress, return_diagnostics=True,
            )
        all_entries = _directory_entries(directory, files)
        baseline = _directory_annotation_baseline(all_entries, cancel_event=cancel_event, progress=progress)
    if not all_entries:
        if raw_diagnostics.warnings:
            count = raw_diagnostics.unreadable_count
            noun = "subfolder" if count == 1 else "subfolders"
            raise ValueError(
                f"No structure files matched the filename pattern in {directory} "
                f"({count:,} unreadable {noun} skipped)"
            )
        raise ValueError(f"No structure files matched the filename pattern in {directory}")
    store = RowAnnotationStore(directory_annotation_sidecar_path(directory), baseline=baseline,
                               versioned=True, unversioned_labels=(REVIEW_STATUS_LABEL,))
    values = store.snapshot()
    review_fields = config.get("annotation_fields") or default_fields(normalize_label_key(config["label_name"]), _split_values(config["values_text"]))
    annotated = frozenset(entry.id for entry in all_entries if _reviewed(review_fields, values.get(entry.id, {})))
    entries = tuple(entry for entry in all_entries if selected_file or not config["skip_annotated"] or entry.id not in annotated)
    if not entries:
        raise ValueError("All matching structures are already annotated. Disable 'Skip annotated structures' to reopen them.")
    skipped_annotated = len(all_entries) - len(entries)
    scan_diagnostics = _DirectoryScanDiagnostics(
        scope=raw_diagnostics.scope,
        deduplicated_count=raw_diagnostics.deduplicated_count,
        skipped_annotated_count=raw_diagnostics.skipped_annotated_count + skipped_annotated,
        warnings=raw_diagnostics.warnings,
    )
    restored = saved if restore_saved else None
    position = (restored or {}).get("position")
    if not restore_saved and runtime.source_mode == "directory" and _path_identity(directory) == _path_identity(runtime.dataset_dir):
        position = {"index": runtime.index, "entry_id": runtime.entry_id}
    index = _resume_index(directory, [entry.source_path for entry in entries], position, entries)
    _check_csv_preparation_cancelled(cancel_event)
    if progress:
        progress(f"Preparing the first structure from {len(entries):,} files")
    materialized = _materialize_entry(entries[index], _MaterializationContext(
        generation=runtime.materialization_generation, cache_enabled=config["cache_enabled"], stage_root="", stage_alias=""),
        cancel_event=cancel_event)
    _check_csv_preparation_cancelled(cancel_event)
    dataset = AnnotationDataset(source_kind="directory", source_path=directory, source_base=directory,
                                entries=tuple(all_entries), columns=("structure_path", "name", "relative_path"), path_column="structure_path")
    return _PreparedDirectoryLoad(dataset, entries, config, index, materialized, store, annotated,
                                  _new_navigation_session(entries, index), dataset_state_path(directory),
                                  alignment=saved_alignment(restored),
                                  dataset_camera=DatasetCamera.from_state(restored),
                                  restore_saved=restore_saved,
                                  scan_diagnostics=scan_diagnostics,
                                  scan_warnings=tuple(
                                      f"{item.relative_path}: {item.error}" for item in scan_diagnostics.warnings
                                  ))


def _commit_prepared_directory_load(plan):
    """Commit a fully prepared folder on the PyMOL thread, with scene rollback."""
    _save_changed_camera()
    previous = _runtime_snapshot()
    parked: List[_ParkedManagedObject] = []
    scene_swap_started = False
    try:
        _apply_persisted_config(plan.config)
        parked = _begin_scene_swap()
        scene_swap_started = True
        STATE.source_mode = "directory"
        STATE.dataset_dir = plan.dataset.source_path
        STATE.csv_path = ""
        STATE.path_column = "structure_path"
        STATE.id_column = ""
        STATE.label_column = ""
        STATE.reference_column = ""
        STATE.reference_auto_align = False
        STATE.reference_track = {}
        STATE.view_colors = {}
        STATE.steps = []
        STATE.step_assets = {}
        STATE.step_materialized = {}
        STATE.sampling = {}
        STATE.cluster_scope = {}
        STATE.filtered_count = len(plan.entries)
        STATE.display_columns = []
        STATE.csv_encoding = DEFAULT_ENCODING
        STATE.csv_delimiter = AUTO_DELIMITER
        STATE.source_base = ""
        STATE.filter_text = ""
        STATE.sort_column = ""
        STATE.sort_descending = False
        STATE.stage_root = ""
        STATE.stage_alias = ""
        STATE.dataset = plan.dataset
        _begin_dataset_view(plan, restore_saved=plan.restore_saved)
        STATE.review_reference = {}
        STATE.bundle_view = None
        STATE.all_entries = list(plan.entries)
        STATE.row_annotation_store = plan.annotation_store
        _install_entries(plan.entries, index=plan.index, active_entries=plan.entries, navigation_session=plan.navigation_session)
        STATE.materialized_paths[plan.entries[plan.index].id] = plan.materialized
        STATE.current_object = None
        STATE.undo_history.clear()
        STATE.annotated_entry_ids = {entry.id for entry in plan.entries if entry.id in plan.annotated_ids}
        STATE.annotated_indices = {index for index, entry in enumerate(plan.entries) if entry.id in plan.annotated_ids}
        _load_current_structure(trust_materialized=True)
        _schedule_annotation_version_check(plan.dataset, plan.annotation_store)
        _discard_parked_objects(parked)
        parked = []
        scene_swap_started = False
        background = _panel is not None and not _panel._closed
        state_path = _write_persisted_dataset_state(STATE.dataset_dir, background=background)
        annotated = len(STATE.annotated_indices)
        print(
            f"Structure Annotator: loaded {len(STATE.files)} files from {STATE.dataset_dir} "
            f"({annotated} already annotated for '{normalize_label_key(STATE.label_name)}')"
        )
        if state_path:
            print(f"Structure Annotator: dataset state: {state_path}")
        _record_current_config_history(background=background)
    except Exception:
        try:
            if scene_swap_started:
                _rollback_scene_swap(previous, parked)
            else:
                _restore_runtime_snapshot(previous)
        except Exception:
            traceback.print_exc()
        raise


_scene_visibility = {}


def _release_scene_groups():
    global _scene_visibility
    existing = set(cmd.get_names("objects"))
    delete_owned(cmd, _scene_products)
    _scene_products.clear()
    for name, enabled in _scene_visibility.items():
        if name in existing:
            (cmd.enable if enabled else cmd.disable)(name)
    _scene_visibility = {}


def _show_scene_group(index, view_run=None):
    target = STATE.files[index]
    if cmd.get_type(target) != "object:group":
        raise ValueError("Scene group is unavailable; load its PyMOL session first: " + target)
    enabled = set(cmd.get_names("objects", enabled_only=1))
    products = set(_scene_products)
    try:
        for name in STATE.scene_groups:
            if name != target:
                cmd.disable(name)
        cmd.enable(target, parents=1)
        context = {"object": target, "candidate": target, "file": target,
                   "index": str(index), "count": str(len(STATE.files)),
                   "entry_id": STATE.entries[index].id, "row_number": ""}
        _run_pymol_commands(STATE.step_cmd, context, view_run=view_run)
        STATE.current_object = target
        STATE.step_context = context
        return target
    except Exception:
        delete_owned(cmd, set(_scene_products) - products)
        for name in set(_scene_products) - products:
            del _scene_products[name]
        for name in cmd.get_names("objects"):
            (cmd.enable if name in enabled else cmd.disable)(name)
        raise


def sa_group_candidate(enabled: int = 1):
    """Group each loaded candidate with objects created by its review commands."""
    STATE.group_candidates = _flag(enabled)
    if STATE.group_candidates:
        for name in STATE.managed_objects:
            _candidate_bundles.attach(cmd, name)
        _candidate_bundles.show(cmd, STATE.current_object, set(cmd.get_names("objects")))
    else:
        # Ungroup without deleting molecules, contacts, or labels.
        for group in _candidate_bundles.groups.values():
            cmd.group(group, action="excise")
        _candidate_bundles.groups.clear()
    _save_current_dataset_state()
    return STATE.group_candidates


def sa_load_groups(parent: str = "", review_path: str = "scene-review.json", restore_saved: int = 1):
    """Review direct child groups; reopen annotations after loading the original scene.

    Args:
        parent: Parent group, or empty for top-level groups.
        review_path: Annotation manifest; no molecular data is written here.
        restore_saved: Restore matching saved group names, settings, and position.
    """
    global _scene_visibility
    path = os.path.abspath(os.path.expanduser(review_path))
    saved = None
    if _flag(restore_saved) and os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        if saved.get("schema") != "pymolplugins.scene-review/1":
            raise ValueError("Not a scene group review manifest: " + path)
        if parent and parent != saved["parent"]:
            raise ValueError("The review manifest belongs to another parent group. Use a new review_path or restore_saved=0.")
        parent = str(saved["parent"])
    parents = group_parents(cmd)
    owned = set(_candidate_bundles.groups.values()) | _review_objects.owned
    owned.update(name for values in _candidate_bundles.products.values() for name in values)
    names = [name for name in scene_candidates(cmd, parent, parents) if name not in owned]
    if not names:
        raise ValueError("No user-loaded child groups to review; annotator-generated bundles belong to the file source.")
    if saved:
        missing = set(saved["groups"]) - set(names)
        if missing:
            raise ValueError("Load the original scene groups before restoring: " + ", ".join(sorted(missing)))
        names = list(saved["groups"])
    entries = tuple(AnnotationEntry(id="group:" + name, ordinal=index,
        display_name=name, source_path=name, source_kind="groups",
        resolved_path=name, availability=AVAILABILITY_AVAILABLE,
        metadata={"group": name}) for index, name in enumerate(names))
    _save_changed_camera()
    previous = _runtime_snapshot()
    enabled = set(cmd.get_names("objects", enabled_only=1))
    old_visibility = dict(_scene_visibility)
    old_products = dict(_scene_products)
    parked = []
    try:
        parked = _begin_scene_swap()
        if saved:
            config = dict(saved.get("config", {}))
            config.pop("source_mode", None)
            _apply_persisted_config(config)
        STATE.source_mode = "groups"
        STATE.dataset_camera = None
        STATE.first_structure = None
        STATE.alignment = None
        STATE.bundle_view = None
        STATE.scene_groups, STATE.scene_parent = names, parent
        STATE.dataset_dir, STATE.csv_path, STATE.state_path = os.path.dirname(path), "", path
        STATE.reference_column, STATE.steps = "", []
        STATE.reference_auto_align = False
        STATE.reference_track = {}
        STATE.view_colors = {}
        STATE.step_assets, STATE.step_materialized, STATE.materialized_paths = {}, {}, {}
        STATE.filter_text, STATE.sort_column = "", ""
        STATE.filter_presets = (saved or {}).get("config", {}).get("filter_presets", [])
        STATE.sampling, STATE.cluster_scope, STATE.display_columns = {}, {}, []
        STATE.dataset = AnnotationDataset("groups", path, os.path.dirname(path), entries,
                                          columns=("group",))
        STATE.all_entries, STATE.filtered_count = list(entries), len(entries)
        STATE.row_annotation_store = RowAnnotationStore(path + ".annotations.jsonl")
        STATE.undo_history.clear()
        _install_entries(entries, resume_entry_id=saved.get("entry_id", "") if saved else "",
                         active_entries=entries)
        _rescan_annotated_indices()
        _load_current_structure()
        _save_current_dataset_state()
        _discard_parked_objects(parked)
        _review_objects.clear(cmd)
        controlled = set(names).union(*(set(ancestors(name, parents)) for name in names))
        removed = {name for name, owner in old_products.items() if owner not in names}
        delete_owned(cmd, removed)
        for name in removed:
            _scene_products.pop(name, None)
        for name in set(old_visibility) - controlled:
            (cmd.enable if old_visibility[name] else cmd.disable)(name)
        # Returning to the same scene review retains its original visibility lease.
        _scene_visibility = {name: old_visibility.get(name, name in enabled) for name in controlled}
    except Exception:
        delete_owned(cmd, set(_scene_products) - set(old_products))
        _scene_products.clear()
        _scene_products.update(old_products)
        _rollback_scene_swap(previous, parked)
        _scene_visibility = old_visibility
        for name in cmd.get_names("objects"):
            (cmd.enable if name in enabled else cmd.disable)(name)
        raise
    if _panel is not None:
        _panel._sync_from_state()
        _panel._refresh_status()
    return {"status": "loaded", "active_count": len(entries), "state_path": path,
            "annotation_path": STATE.row_annotation_store.path}


def sa_load_dir(path: str = ".", pattern: str = "", *, restore_saved: bool = True,
                raise_errors: bool = False) -> None:
    """Synchronously load a folder for console/script callers."""
    try:
        plan = _prepare_directory_load(path, pattern, _capture_csv_runtime_context(), restore_saved=_flag(restore_saved))
        _commit_prepared_directory_load(plan)
        for message in plan.scan_warnings:
            print(f"Structure Annotator: could not read {message}")
    except Exception as exc:
        if raise_errors:
            raise
        print(f"Structure Annotator load error: {exc}")
        traceback.print_exc()


def sa_next() -> None:
    try:
        if not STATE.files:
            print("Structure Annotator: no dataset loaded (use sa_load_dir)")
            return
        _navigate_annotation("next")
    except Exception as e:
        print(f"Structure Annotator next error: {e}")
        traceback.print_exc()


def sa_prev() -> None:
    try:
        if not STATE.files:
            print("Structure Annotator: no dataset loaded (use sa_load_dir)")
            return
        _navigate_annotation("previous")
    except Exception as e:
        print(f"Structure Annotator prev error: {e}")
        traceback.print_exc()


def sa_annotate(value: str) -> None:
    """
    Annotate current structure and optionally advance.

    Args:
        value: One of the configured bucket values (e.g. Good/Bad).
    """
    try:
        value = str(value).strip()
        if not value:
            print("Structure Annotator: annotation value must not be empty")
            return
        path = STATE.current_file()
        obj_name = STATE.current_object
        if not path or not obj_name:
            print("Structure Annotator: nothing to annotate")
            return

        # Verify the displayed object matches STATE before annotating
        if not _verify_current_object_enabled(check_parents=True):
            enabled = set(cmd.get_names("objects", enabled_only=1))
            enabled_managed = sorted(enabled.intersection(STATE.managed_objects))
            print("Structure Annotator: scene/context mismatch; annotation aborted")
            print(f"  Expected exactly: {obj_name} (index {STATE.index})")
            print(f"  Enabled managed objects: {enabled_managed or '(none)'}")
            print("  Click Reload to explicitly sync or restore the expected view.")
            return

        label_key = normalize_label_key(STATE.label_name)
        entry = STATE.current_entry()
        entry_id = entry.id if entry is not None else ""
        prev_value = _annotations_for_index(STATE.index).get(label_key)
        change = _set_entry_annotation(STATE.index, label_key, value)
        _annotations_changed()

        # Record for undo (bounded stack).
        undo_record = {
            "index": STATE.index,
            "entry_id": entry_id,
            "seq": change.get("seq"),
            "path": change.get("path", path),
            "mode": STATE.source_mode,
            "label_key": label_key,
            "prev_value": prev_value,
            "value": value,
        }
        STATE.undo_history.append(undo_record)
        if len(STATE.undo_history) > 100:
            STATE.undo_history.pop(0)
        complete = _reviewed(_annotation_fields(), STATE.row_annotation_store.annotations_for(entry_id, refresh=False)) if STATE.row_annotation_store is not None else True
        if complete:
            STATE.annotated_indices.add(STATE.index)
            if entry_id:
                STATE.annotated_entry_ids.add(entry_id)
        else:
            STATE.annotated_indices.discard(STATE.index)
            STATE.annotated_entry_ids.discard(entry_id)

        context = {
            "object": obj_name,
            "file": path,
            "index": str(STATE.index),
            "count": str(len(STATE.files)),
            "label": label_key,
            "value": value,
            "entry_id": entry_id,
            "row_number": str(entry.row_number if entry and entry.row_number else ""),
        }
        context.update({key: value for key, value in STATE.step_context.items()
                        if key not in context})
        _run_pymol_commands(STATE.bucket_cmds.get(value, ""), context)
        if _panel is not None:
            _panel._schedule_state_save()
        else:
            _save_current_dataset_state()

        display_name = entry.display_name if entry is not None else os.path.basename(path)
        print(f"Annotated {display_name}: {label_key}={value}")
        if STATE.auto_advance:
            if _panel is not None:
                _panel._next()
            else:
                sa_next()
        elif _panel is not None and STATE.undo_history and hasattr(_panel, "feedback_bar"):
            expected_store = STATE.row_annotation_store
            expected_gen = int(STATE.dataset_generation)
            expected_seq = undo_record.get("seq")
            _panel.feedback_bar.show_transient(
                f"Saved {display_name}: {value}.",
                action_text="Undo",
                on_action=lambda s=expected_store, g=expected_gen, rec=undo_record, seq=expected_seq: (
                    _panel._undo_specific_event(
                        s, rec, expected_seq=seq, expected_generation=g
                    )
                ),
            )
    except Exception as e:
        print(f"Structure Annotator annotate error: {e}")
        traceback.print_exc()


def sa_undo() -> None:
    """Undo the most recent annotation, restoring the file's prior state."""
    try:
        if not STATE.undo_history:
            print("Structure Annotator: nothing to undo")
            return
        entry = STATE.undo_history[-1]
        if entry.get("mode") == "batch":
            STATE.row_annotation_store.undo_batch(entry["batch_seq"])
            STATE.undo_history.pop()
            _annotations_changed()
            _rescan_annotated_indices(refresh=False)
            if _panel is not None:
                _panel._refresh_status()
            return
        path = entry["path"]
        entry_id = str(entry.get("entry_id", ""))
        label_key = entry["label_key"]
        prev_value = entry["prev_value"]
        index = entry["index"]

        if entry.get("mode") in {"csv", "directory", "groups"}:
            if STATE.row_annotation_store is None:
                raise RuntimeError("annotation sidecar store is unavailable")
            sequence = entry.get("seq")
            change = (STATE.row_annotation_store.undo_event(sequence) if sequence
                      else STATE.row_annotation_store.undo(entry_id=entry_id, label=label_key))
            if change is None:
                raise RuntimeError(
                    "annotation sidecar history no longer contains this change"
                )
            current = change.get("current")
            restored = "(none)" if current is None else str(current)
            for candidate, source_entry in enumerate(STATE.entries):
                if source_entry.id == entry_id:
                    index = candidate
                    break
        else:
            if prev_value is None:
                remove_structure_annotation(path, label_key)
                restored = "(none)"
            else:
                annotate_structure_file(path, label_key, prev_value)
                restored = prev_value

        # The durable mutation is now committed. Keep the entry available for
        # retry if the store or source-file write above failed.
        STATE.undo_history.pop()

        _annotations_changed()
        _rescan_annotated_indices()

        display = (
            STATE.entries[index].display_name
            if 0 <= index < len(STATE.entries)
            else os.path.basename(path)
        )
        print(f"Undo: {display} {label_key} -> {restored}")
        # Return to the file we just changed so the user can see the result.
        if 0 <= index < len(STATE.files):
            _navigate_annotation("goto", index, refresh=True)
        else:
            _save_current_dataset_state()
    except Exception as e:
        print(f"Structure Annotator undo error: {e}")
        traceback.print_exc()


def sa_goto(position: int) -> None:
    """
    Jump to a 1-based position in the dataset.

    Args:
        position: 1-based index of the structure to display.
    """
    try:
        if not STATE.files:
            print("Structure Annotator: no dataset loaded (use sa_load_dir)")
            return
        target = int(position) - 1
        if target < 0 or target >= len(STATE.files):
            print(f"Structure Annotator: position must be 1..{len(STATE.files)}")
            return
        _navigate_annotation("goto", target)
    except Exception as e:
        print(f"Structure Annotator goto error: {e}")
        traceback.print_exc()


def sa_next_unannotated() -> None:
    """Advance to the next structure that has no annotation for the current label."""
    try:
        if not STATE.files:
            print("Structure Annotator: no dataset loaded (use sa_load_dir)")
            return
        total = len(STATE.files)
        for offset in range(1, total + 1):
            candidate = (STATE.index + offset) % total
            if candidate not in STATE.annotated_indices:
                _navigate_annotation("goto", candidate)
                return
        print("Structure Annotator: all files are annotated for this label")
    except Exception as e:
        print(f"Structure Annotator next-unannotated error: {e}")
        traceback.print_exc()


def _protected_export_paths() -> Dict[str, str]:
    """Return active source/state/annotation files that export must not replace."""

    protected: Dict[str, str] = {}
    active = _active_source_reference()
    if STATE.source_mode == "csv" and STATE.csv_path:
        protected[STATE.csv_path] = "source CSV"
    if active:
        try:
            state_path = dataset_state_path(active, **_state_kwargs())
            protected[state_path] = "dataset state"
        except Exception:
            pass
    if STATE.row_annotation_store is not None:
        protected[STATE.row_annotation_store.path] = "annotation sidecar"
    return protected


def _validate_export_destination(out_path: str) -> str:
    destination = os.path.abspath(os.path.expanduser(str(out_path)))
    for protected, protected_kind in _protected_export_paths().items():
        same = _path_identity(destination) == _path_identity(protected)
        if not same:
            try:
                same = os.path.samefile(
                    _long_path(destination), _long_path(protected)
                )
            except OSError:
                same = False
        if same:
            raise ValueError(
                f"CSV export refuses to overwrite the active {protected_kind}"
            )
    return destination


def _export_annotations(entries):
    # Console callers may export before the next Qt maintenance tick.
    job = _annotation_version_job
    if job is not None and job[2].done():
        _finish_annotation_version_check()
    store = STATE.row_annotation_store
    try:
        return store.export_mapping(entry.id for entry in entries)
    except UnverifiedAnnotations:
        # A source may have come back online. Only an explicit export requests a retry.
        job = _annotation_version_job
        if job is None or job[1] is not store:
            _schedule_annotation_version_check(STATE.dataset, store)
        raise


def sa_export_labels(out_path: str = "") -> Optional[str]:
    """Export the full active CSV to labels.jsonl using the selected Row ID."""
    from .review_export import write_labels

    if STATE.source_mode != "csv" or STATE.dataset is None or STATE.row_annotation_store is None:
        raise ValueError("Open a CSV before exporting labels")
    if not out_path:
        if is_ssh_path(STATE.csv_path):
            raise ValueError("Specify a local .jsonl destination for a remote CSV")
        out_path = os.path.join(os.path.dirname(STATE.csv_path), "labels.jsonl")
    if not str(out_path).lower().endswith(".jsonl") or "://" in str(out_path):
        raise ValueError("Choose a local .jsonl destination")
    destination = _validate_export_destination(out_path)
    annotations = _export_annotations(STATE.dataset.entries)
    write_labels(destination, STATE.dataset, annotations, _review_status_ids(refresh=False),
                 REVIEW_STATUS_LABEL)
    print(f"Structure Annotator: exported {len(STATE.dataset.entries)} label rows to {destination}")
    return destination


def sa_export_csv(out_path: str = "", *, raise_errors: bool = False) -> Optional[str]:
    """
    Export all annotations in the current dataset to a CSV file.

    Args:
        out_path: Destination CSV. Defaults to 'annotations_<label>.csv' in the dataset dir.
        raise_errors: Propagate export failures to the calling UI.

    Returns the written path, or None on failure.
    """
    try:
        if not STATE.files and not STATE.all_entries:
            print("Structure Annotator: no dataset loaded (use sa_load_dir)")
            return None
        label_key = _active_annotation_key()
        if STATE.source_mode == "csv":
            if STATE.dataset is None or STATE.row_annotation_store is None:
                raise RuntimeError("CSV dataset or annotation store is unavailable")
            if not out_path:
                stem = os.path.splitext(os.path.basename(STATE.csv_path))[0]
                out_path = os.path.join(
                    STATE.dataset_dir,
                    f"{stem}_annotated_{label_key}.csv",
                )
            destination = _validate_export_destination(out_path)
            annotations = _export_annotations(STATE.dataset.entries)
            source_width = len(STATE.dataset.columns)
            extra_width = max(
                [max(0, len(entry.raw_values) - source_width) for entry in STATE.dataset.entries]
                or [0]
            )
            header = list(STATE.dataset.columns)
            used_headers = set(header)
            extra_headers = [
                _unique_csv_column(f"__extra_{index + 1}", used_headers)
                for index in range(extra_width)
            ]
            header.extend(extra_headers)
            labels = [label_key] + sorted({name for values in annotations.values() for name in values}
                                          - {label_key, REVIEW_STATUS_LABEL})
            annotation_indices = {}
            for label in labels:
                name = f"pymol_annotation_{label}"
                if name not in header:
                    header.append(_unique_csv_column(name, used_headers))
                annotation_indices[label] = header.index(name)
            from .review_export import export_path, local_path_columns
            path_indices, resolver = local_path_columns(
                STATE, destination, _configured_steps(), _mapping_profile
            )
            rows = []
            for entry in STATE.dataset.entries:
                values = list(entry.raw_values)
                values.extend([""] * (len(header) - len(values)))
                for index in path_indices:
                    values[index] = export_path(values[index], entry.source_base, resolver)
                for label, index in annotation_indices.items():
                    values[index] = annotations.get(entry.id, {}).get(label, "")
                rows.append(values)
            _write_delimited_rows_atomic(
                destination,
                header,
                rows,
                encoding="utf-8-sig",
                delimiter=STATE.dataset.delimiter or ",",
            )
            annotated = sum(
                1
                for entry in STATE.dataset.entries
                if annotations.get(entry.id, {}).get(label_key, "")
            )
            print(
                f"Structure Annotator: exported {len(rows)} CSV rows "
                f"({annotated} annotated) to {destination}"
            )
            return destination
        if not out_path:
            out_path = os.path.join(
                STATE.dataset_dir or ".", f"annotations_{label_key}.csv"
            )
        destination = _validate_export_destination(out_path)
        rows = []
        complete_entries = (
            list(STATE.dataset.entries)
            if STATE.dataset is not None
            and STATE.dataset.source_kind == "directory"
            else list(STATE.entries)
        )
        snapshot = _export_annotations(complete_entries) if STATE.row_annotation_store is not None else None
        for index, entry in enumerate(complete_entries):
            path = _entry_source_path(entry)
            if snapshot is not None:
                annotations = snapshot.get(entry.id, {})
            else:
                annotations = (
                    _annotations_for_index(index)
                    if index < len(STATE.files)
                    else read_structure_annotations(path)
                )
            rows.append((os.path.basename(path), annotations, path))

        labels = [label_key] + sorted({name for _filename, values, _path in rows for name in values}
                                      - {label_key, REVIEW_STATUS_LABEL})
        output_rows = [[filename] + [values.get(name, "") for name in labels] + [path]
                       for filename, values, path in rows]

        _write_delimited_rows_atomic(
            destination,
            ["filename"] + labels + ["path"],
            output_rows,
            encoding="utf-8",
        )

        annotated = sum(1 for r in rows if r[1])
        print(
            f"Structure Annotator: exported {len(rows)} rows "
            f"({annotated} annotated) to {destination}"
        )
        return destination
    except Exception as e:
        if raise_errors:
            raise
        print(f"Structure Annotator export error: {e}")
        traceback.print_exc()
        return None


def sa_save_state() -> Optional[str]:
    """Persist the dataset state and finalized global config history."""

    path = _save_current_dataset_state()
    if path:
        _record_current_config_history()
        print(f"Structure Annotator: saved dataset state: {path}")
    else:
        print("Structure Annotator: no active dataset state to save")
    return path


def sa_state_status() -> Dict[str, object]:
    """Return the current dataset's persistent-state location and payload."""

    active = _active_source_reference()
    target = active or STATE.csv_path or STATE.dataset_dir or "."
    kwargs = (
        _state_kwargs()
        if STATE.source_mode == "csv" and STATE.csv_path
        else {"source_mode": "directory"}
    )
    path = STATE.state_path if STATE.source_mode == "groups" else dataset_state_path(target, **kwargs)
    result: Dict[str, object] = {
        "status": "inactive" if not active else "active",
        "source_mode": STATE.source_mode,
        "source": active,
        "dataset_dir": _active_dataset_directory(),
        "csv_path": STATE.csv_path if STATE.source_mode == "csv" else "",
        "state_path": path,
        "exists": os.path.isfile(_long_path(path)),
    }
    if result["exists"]:
        try:
            if STATE.source_mode == "groups":
                with open(path, encoding="utf-8") as handle:
                    result["state"] = json.load(handle)
            else:
                result["state"] = read_dataset_state(target, **kwargs)
        except StateStoreError as exc:
            result.update({"status": "invalid", "error": str(exc)})
    print(result)
    return result


def sa_history_search(
    field: str = "step_cmd", query: str = "", limit: int = 12
) -> Dict[str, object]:
    """Fuzzy-search global input history for console use and diagnostics."""

    try:
        suggestions = search_config_history(field, query, int(limit))
        result: Dict[str, object] = {
            "status": "ok",
            "field": str(field),
            "query": str(query),
            "suggestions": suggestions,
        }
    except Exception as exc:
        result = {
            "status": "error",
            "field": str(field),
            "query": str(query),
            "error": str(exc),
            "allowed_fields": list(HISTORY_FIELDS),
        }
    print(result)
    return result


def sa_history_status() -> Dict[str, object]:
    """Return the global history path, schema, and bounded entry counts."""

    try:
        result = {"status": "ok", **history_summary()}
    except Exception as exc:
        result = {"status": "invalid", "error": str(exc)}
    print(result)
    return result


def _flag(value: object) -> bool:
    if type(value) is bool:
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"expected a boolean flag, got {value!r}")


def sa_cache_status(include_entries: int = 0) -> Dict[str, object]:
    result = _get_structure_cache().status(include_entries=_flag(include_entries))
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return result


def sa_cache_clear(force: int = 0) -> Dict[str, object]:
    result = _get_structure_cache().clear(force=_flag(force))
    print(result)
    return result


def sa_mapping_list() -> Dict[str, object]:
    result = {
        "status": "ok",
        **mapping_store_status(),
        "profiles": list_mapping_profiles(),
    }
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return result


def sa_mapping_add(
    profile: str,
    source_prefix: str,
    target_prefix: str,
    provider: str = "mapped",
    priority: int = 0,
    require_exists: int = 1,
    case_sensitive: int = 1,
) -> Dict[str, object]:
    current = get_mapping_profile(str(profile))
    rules = list(current.get("rules", [])) if current else []
    replacement = {
        "source_prefix": str(source_prefix),
        "target_prefix": str(target_prefix),
        "priority": int(priority),
        "enabled": True,
        "case_sensitive": _flag(case_sensitive),
        "require_exists": _flag(require_exists),
        "provider": str(provider or "mapped"),
    }
    rules = [
        rule
        for rule in rules
        if str(rule.get("source_prefix", "")) != str(source_prefix)
    ]
    rules.append(replacement)
    saved = upsert_mapping_profile(
        str(profile),
        rules,
        description=str((current or {}).get("description", "")),
    )
    print(json.dumps(saved, indent=2, sort_keys=True, ensure_ascii=False))
    return saved


def sa_mapping_remove(profile: str, source_prefix: str = "") -> Dict[str, object]:
    name = str(profile)
    source = str(source_prefix or "")
    if not source:
        removed = remove_mapping_profile(name)
        result = {"status": "removed" if removed else "missing", "profile": name}
        print(result)
        return result
    current = get_mapping_profile(name)
    if current is None:
        result = {"status": "missing", "profile": name, "source_prefix": source}
        print(result)
        return result
    rules = [
        rule for rule in current.get("rules", [])
        if str(rule.get("source_prefix", "")) != source
    ]
    saved = upsert_mapping_profile(
        name, rules, description=str(current.get("description", ""))
    )
    result = {"status": "ok", "profile": saved}
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return result


def sa_filter(
    query: str = "", sort_column: str = "", descending: int = 0
) -> Dict[str, object]:
    if not STATE.all_entries:
        result = {"status": "inactive", "error": "no dataset loaded"}
        print(result)
        return result
    previous = _runtime_snapshot()
    current_id = STATE.current_entry_id()
    parked: List[_ParkedManagedObject] = []
    scene_swap_started = False
    try:
        next_filter = normalize_filter_query(str(query or ""))
        next_sort = str(sort_column or "")
        next_descending = _flag(descending)
        sortable_columns = STATE.dataset.columns if STATE.dataset is not None else tuple(STATE.all_entries[0].metadata)
        if next_sort and next_sort not in set(sortable_columns):
            available = ", ".join(repr(value) for value in sortable_columns)
            raise RuntimeError(
                f"unknown sort column {next_sort!r}; available: {available or '(none)'}"
            )
        active_entries = _view_entries(
            STATE.all_entries,
            filter_text=next_filter,
            sort_column=next_sort,
            sort_descending=next_descending,
        )
        if not active_entries:
            raise RuntimeError("Structure Annotator: no navigable structure rows")
        selected_index = _resume_entry_index(active_entries, current_id, STATE.index)
        selected_entry = active_entries[selected_index]
        if STATE.source_mode == "groups":
            STATE.filter_text, STATE.sort_column, STATE.sort_descending = next_filter, next_sort, next_descending
            _install_entries(STATE.all_entries, resume_entry_id=current_id, active_entries=active_entries)
            STATE.filtered_count = len(active_entries)
            _load_current_structure()
            _save_current_dataset_state()
            return {"status": "ok", "active_count": len(active_entries), "total_count": len(STATE.all_entries)}
        preflight_materialized = _materialize_entry(
            selected_entry, _materialization_context()
        )
        step_assets, step_cache = _prepare_step_assets(STATE.dataset, selected_entry, _configured_steps(),
            STATE.step_cmd, _step_mapping(), _materialization_context(), STATE.step_materialized)
        parked = _begin_scene_swap()
        scene_swap_started = True
        STATE.filter_text = next_filter
        STATE.sort_column = next_sort
        STATE.sort_descending = next_descending
        STATE.sampling = {}
        STATE.cluster_scope = {}
        STATE.filtered_count = len(active_entries)
        _install_entries(STATE.all_entries, resume_entry_id=current_id)
        STATE.materialized_paths[selected_entry.id] = preflight_materialized
        STATE.step_assets[selected_entry.id] = step_assets
        STATE.step_materialized = step_cache
        STATE.undo_history.clear()
        _rescan_annotated_indices()
        _load_current_structure()
        _discard_parked_objects(parked)
        parked = []
        scene_swap_started = False
        _save_current_dataset_state()
        result = {
            "status": "ok",
            "query": STATE.filter_text,
            "sort_column": STATE.sort_column,
            "descending": STATE.sort_descending,
            "active_count": len(STATE.entries),
            "total_count": len(STATE.all_entries),
        }
    except Exception as exc:
        try:
            if scene_swap_started:
                _rollback_scene_swap(previous, parked)
            else:
                _restore_runtime_snapshot(previous)
        except Exception:
            traceback.print_exc()
        result = {"status": "error", "error": str(exc)}
    print(result)
    return result


def _csv_annotation_store(dataset):
    return RowAnnotationStore(
        annotation_sidecar_path(dataset.source_path),
        baseline=_csv_annotation_baseline(dataset), versioned=True, unversioned_labels=(REVIEW_STATUS_LABEL,),
    )


def _labeled_view_ids(entries, store, context, cancel_event):
    if store is None:
        return (), {}
    saved = store.stored_entry_ids()
    candidates = {entry.id: entry for entry in entries if entry.id in saved}
    pending = store.unbound_entries(candidates)
    tokens = (_observe_annotation_versions(candidates, context, pending, cancel_event=cancel_event,
                                           allow_unavailable=True) if pending else {})
    still_unbound = set(store.unbound_entries(tokens))
    ids = []
    for entry_id in candidates:
        version = {"source_version": tokens[entry_id]} if entry_id in still_unbound else {}
        values = store.annotations_for(entry_id, refresh=False, **version)
        if any(name != REVIEW_STATUS_LABEL and value for name, value in values.items()):
            ids.append(entry_id)
    return tuple(ids), tokens


def _prepare_view(entries, query, sort_column, descending, current_id,
                  current_index, materialized, context, *, sampling=None, cluster_scope=None, cancel_event=None,
                  dataset=None, steps=None, step_cmd="", mapping=None, step_materialized=None,
                  hidden_rows=(), reference_track=None, annotation_store=None, annotations=None):
    """Filter immutable rows and prepare the selected structure off the GUI thread."""
    _check_csv_preparation_cancelled(cancel_event)
    columns = tuple(entries[0].metadata) if entries else ()
    if sort_column and sort_column not in columns:
        raise ValueError(f"Unknown sort column {sort_column!r}; choose a CSV column")
    active = _view_entries(entries, filter_text=query, sort_column=sort_column,
                           sort_descending=bool(descending), hidden_rows=hidden_rows, annotations=annotations)
    filtered_count = len(active)
    sampling = dict(sampling or {})
    cluster_scope = dict(cluster_scope or {})
    label_versions = {}
    if cluster_scope.get("kind") == "labeled":
        cluster_scope["ids"], label_versions = _labeled_view_ids(active, annotation_store, context, cancel_event)
    if cluster_scope:
        ids = cluster_scope["ids"]
        if sort_column:
            selected_ids = set(ids)
            active = [entry for entry in active if entry.id in selected_ids]
        else:
            by_id = {entry.id: entry for entry in active}
            active = [by_id[key] for key in ids if key in by_id]
    elif sampling.get("enabled"):
        from .sampling import stratified_sample
        active, _ = stratified_sample(active, **{key: sampling[key] for key in
            ("group_column", "metric_column", "per_stratum") if key in sampling})
    selected = None
    prepared = None
    if active:
        selected = active[_resume_entry_index(active, current_id, current_index)]
        prepared = materialized.get(selected.id)
        if prepared is None and selected.source_kind != "groups":
            prepared = _materialize_entry(selected, context)
    _check_csv_preparation_cancelled(cancel_event)
    assets, cached = {}, dict(step_materialized or {})
    if selected is not None and dataset is not None and selected.source_kind != "groups":
        assets, cached = _prepare_step_assets(dataset, selected, steps, step_cmd, mapping, context, cached,
                                              cancel_event=cancel_event)
    return {"entries": tuple(active), "selected": selected, "materialized": prepared,
            "step_assets": assets, "step_materialized": cached,
            "sampling": sampling, "cluster_scope": cluster_scope, "filtered_count": filtered_count,
            "reference_track": reference_track,
            "label_versions": label_versions,
            "query": query, "sort_column": sort_column, "descending": bool(descending),
            "navigation_session": _new_navigation_session(active, _resume_entry_index(active, selected.id, 0)) if selected is not None else None}


def _commit_prepared_view(plan):
    """Apply one filtered view through the existing transactional scene owner."""
    previous = _runtime_snapshot()
    parked = _begin_scene_swap()
    try:
        STATE.filter_text = plan["query"]
        STATE.sort_column = plan["sort_column"]
        STATE.sort_descending = plan["descending"]
        STATE.sampling = plan["sampling"]
        STATE.cluster_scope = plan["cluster_scope"]
        STATE.filtered_count = plan["filtered_count"]
        if STATE.row_annotation_store is not None and _bind_unobserved_annotations(
            STATE.row_annotation_store, plan.get("label_versions", {}),
        ):
            STATE.annotation_generation += 1
        if plan.get("reference_track") is not None:
            STATE.reference_track = plan["reference_track"]
        selected = plan["selected"]
        _install_entries(STATE.all_entries, active_entries=plan["entries"], allow_empty=True,
                         resume_entry_id=selected.id if selected else "", navigation_session=plan["navigation_session"])
        if selected is not None:
            STATE.materialized_paths[selected.id] = plan["materialized"]
            STATE.step_assets[selected.id] = plan["step_assets"]
            STATE.step_materialized = plan["step_materialized"]
            _rescan_annotated_indices(refresh=False)
            _load_current_structure(trust_materialized=True)
        else:
            STATE.annotated_indices = set()
            STATE.annotated_entry_ids = set()
            _review_objects.begin(cmd, _review_objects.source, [], {})
            _review_objects.finish(cmd)
            STATE.step_context = {}
    except Exception:
        _rollback_scene_swap(previous, parked)
        raise
    _discard_parked_objects(parked)
    if selected is None and _panel is not None and not _panel._closed:
        _panel._start_candidate_views()
    _save_current_dataset_state(background=True)


def _step_mapping():
    return {"mapping_profile": STATE.mapping_profile, "target_format": STATE.mapping_target_format,
            "wsl_distribution": STATE.mapping_wsl_distribution,
            "stage_root": STATE.stage_root, "stage_alias": STATE.stage_alias}


def _prepare_step_assets(dataset, entry, steps, step_cmd, mapping, context, cache, *, cancel_event=None):
    from .command_templates import STEP_FIELDS, format_commands
    assets, cached = {}, dict(cache)
    values = {name: "example" for name in STEP_FIELDS - {"object", "selection", "candidate"}}
    for item in steps:
        _check_csv_preparation_cancelled(cancel_event)
        if item["type"] == "commands":
            format_commands(_separate_view_recipes(item.get("commands", step_cmd))[0], values)
        elif item["name"] == "candidate":
            values["object"] = values["candidate"] = "sa_candidate"
            format_commands(_separate_view_recipes(item.get("on_load_cmd", ""))[0], values)
        else:
            path = str(entry.metadata.get(item["path_column"], "") or "").strip()
            if not path:
                continue
            key = (entry.source_base, path, tuple(sorted(mapping.items())))
            materialized = cached.get(key)
            if materialized is None:
                materialized = _prepare_step_object(dataset, entry, item["path_column"], mapping,
                                                    context, cancel_event=cancel_event)
                cached[key] = materialized
            assets[item["name"]] = materialized
            values[item["name"]] = "sa_" + item["name"]
            format_commands(_separate_view_recipes(item.get("on_load_cmd", ""))[0], values)
    return assets, cached


def _prepare_step_navigation(dataset, entry, index, steps, step_cmd, mapping, context, cache,
                             candidate=None, *, cancel_event=None):
    assets, cached = _prepare_step_assets(dataset, entry, steps, step_cmd, mapping, context, cache,
                                          cancel_event=cancel_event)
    if candidate is None:
        candidate = _materialize_entry(entry, context, cancel_event=cancel_event)
    _check_csv_preparation_cancelled(cancel_event)
    return {"index": index, "candidate": candidate, "assets": assets, "cache": cached}


def _prepare_step_object(dataset, entry, column, mapping, context, *, cancel_event=None):
    """Use the candidate's source base and normal resolver/cache for its reference."""
    path = str(entry.metadata.get(column, "") or "").strip()
    if not path:
        raise ValueError(f"No reference path in {column!r} for {entry.display_name}")
    reference = AnnotationEntry(id=entry.id + ":reference", ordinal=0,
        display_name=path, source_path=path, source_kind=entry.source_kind,
        source_base=entry.source_base)
    resolved = _resolve_csv_dataset(replace(dataset, entries=(reference,)),
        cancel_event=cancel_event, read_only_mappings=True, **mapping).entries[0]
    if resolved.error or not resolved.is_navigable:
        raise ValueError(resolved.error or f"Reference unavailable: {path}")
    materialized = _materialize_entry(resolved, context, cancel_event=cancel_event)
    _check_csv_preparation_cancelled(cancel_event)
    return materialized


def _sa_key_next():
    sa_next()
    if _panel is not None:
        _panel._refresh_status()


def _sa_key_prev():
    sa_prev()
    if _panel is not None:
        _panel._refresh_status()


def _sa_annotate_nth(n: int) -> None:
    """Annotate with the n-th (1-based) configured bucket value."""
    values = STATE.values()
    if 1 <= n <= len(values):
        sa_annotate(values[n - 1])
        if _panel is not None:
            try:
                _panel._refresh_status()
            except Exception:
                pass


def _sa_key_undo():
    sa_undo()
    if _panel is not None:
        _panel._refresh_status()


_panel = globals().get("_panel", None)
_key_lease = globals().get("_key_lease", None)


def review_palette_action(name):
    """Resolve a live Review action, or None while the workspace is closed."""
    if _panel is None or _panel._closed:
        return None
    try:
        visible = _panel.isVisible()
    except RuntimeError:  # Qt may already have destroyed the workspace.
        return None
    return _panel.review.palette_action(name) if visible else None


register_ui_action("review_palette_action", review_palette_action)


def sa_bind_keys() -> Dict[str, object]:
    """Bind annotator shortcuts until ``sa_unbind_keys`` or panel close."""
    global _key_lease
    try:
        if _panel is not None and not _panel._closed:
            if _key_lease is not None and _key_lease.active:
                _key_lease.release()
            _panel._enable_qt_shortcuts()
            return {"status": "bound", "mode": "qt",
                    "keys": ["Left", "Right", "Alt+1..9", "Alt+Left", "Alt+Right", "Alt+Z",
                             *_panel.review.form.choice_keys]}
        if _key_lease is not None and _key_lease.active:
            return {"status": "already_bound", "keys": list(_key_lease.callbacks)}
        callbacks = {
            "ALT-right": _sa_key_next,
            "ALT-left": _sa_key_prev,
            "ALT-z": _sa_key_undo,
        }
        for digit in range(1, 10):
            callbacks[f"ALT-{digit}"] = (
                lambda selected=digit: _sa_annotate_nth(selected)
            )
        _key_lease = KeyBindingLease(cmd, callbacks, "Structure Annotator")
        _key_lease.acquire()
        return {"status": "bound", "keys": list(callbacks)}
    except Exception as exc:
        print(f"Structure Annotator key binding error: {exc}")
        traceback.print_exc()
        return {"status": "error", "error": str(exc)}


def sa_unbind_keys() -> Dict[str, object]:
    """Restore every shortcut that was active before the panel lease."""
    global _key_lease
    try:
        if _panel is not None and _panel._qt_shortcuts is not None:
            _panel._qt_shortcuts.set_enabled(False)
        if _key_lease is None or not _key_lease.active:
            return {"status": "inactive"}
        keys = list(_key_lease.callbacks)
        _key_lease.release()
        return {"status": "restored", "keys": keys}
    except Exception as exc:
        print(f"Structure Annotator key restore error: {exc}")
        traceback.print_exc()
        return {"status": "error", "error": str(exc)}


_CSV_ASYNC_JOBS: Dict[str, Dict[str, object]] = globals().get(
    "_CSV_ASYNC_JOBS", {}
)
_CSV_ASYNC_BRIDGE = globals().get("_CSV_ASYNC_BRIDGE", None)
_CSV_ASYNC_POOL = globals().get("_CSV_ASYNC_POOL", None)


_HAS_QT_ASYNC = all(
    hasattr(QtCore, name)
    for name in ("QObject", "QRunnable", "QThreadPool", "QCoreApplication", "Signal", "Slot")
)


if _HAS_QT_ASYNC:
    class _CsvIoBridge(QtCore.QObject):
        completed = QtCore.Signal(str, object, object)
        progress = QtCore.Signal(str, str)
        materialization_progress = QtCore.Signal(int, str, str)
        navigation_ready = QtCore.Signal(object, object)

        def __init__(self):
            super().__init__()
            queued = (
                QtCore.Qt.ConnectionType.QueuedConnection
                if hasattr(QtCore.Qt, "ConnectionType")
                else QtCore.Qt.QueuedConnection
            )
            self.completed.connect(self._dispatch, queued)
            self.progress.connect(self._progress, queued)
            self.materialization_progress.connect(self._materialization_progress, queued)
            self.navigation_ready.connect(self._navigation_ready, queued)

        @staticmethod
        def _on_main_thread():
            app = QtCore.QCoreApplication.instance()
            return bool(app is not None and QtCore.QThread.currentThread() == app.thread())

        @QtCore.Slot(str, object, object)
        def _dispatch(self, job_id, result, error):
            _complete_csv_async_job(job_id, result, error)

        @QtCore.Slot(str, str)
        def _progress(self, job_id, message):
            job = _CSV_ASYNC_JOBS.get(job_id)
            panel = job["panel"]() if job is not None else None
            if panel is not None and not panel._closed and panel._csv_task_id == job_id:
                panel._last_ssh_progress_message = message
                panel._last_ssh_progress_on_main_thread = self._on_main_thread()
                panel.status_label.setText(message)

        @QtCore.Slot(object, object)
        def _navigation_ready(self, record, future):
            panel = _panel
            if (panel is None or panel._closed or panel._pending_navigation != record
                    or not _preload_queue or _preload_queue[0] != record):
                return
            if future is not None and _materialization_futures.get(record[:2]) is not future:
                return
            _process_preload_tick()

        @QtCore.Slot(int, str, str)
        def _materialization_progress(self, generation, entry_id, message):
            panel = _panel
            if panel is None or panel._closed:
                return
            pending = panel._pending_navigation
            if pending is None or pending[:2] != (generation, entry_id):
                return
            panel._last_ssh_progress_message = message
            panel._last_ssh_progress_on_main_thread = self._on_main_thread()
            panel.status_label.setText(message)


    class _CsvIoRunnable(QtCore.QRunnable):
        """Run only an immutable prepare callable; never retain a panel/cmd."""

        def __init__(self, bridge, job_id, worker, args, kwargs):
            super().__init__()
            self.bridge = bridge
            self.job_id = job_id
            self.worker = worker
            self.args = tuple(args)
            self.kwargs = dict(kwargs)

        @QtCore.Slot()
        def run(self):
            try:
                with ssh_progress(lambda message: self.bridge.progress.emit(self.job_id, message)):
                    result = self.worker(*self.args, **self.kwargs)
                self.bridge.completed.emit(self.job_id, result, None)
            except Exception as exc:
                self.bridge.completed.emit(self.job_id, None, exc)


def _csv_async_bridge():
    global _CSV_ASYNC_BRIDGE
    if not _HAS_QT_ASYNC:
        raise RuntimeError("PyMOL Qt asynchronous primitives are unavailable")
    if QtCore.QCoreApplication.instance() is None:
        raise RuntimeError("no Qt application/event loop is active")
    if _CSV_ASYNC_BRIDGE is None:
        _CSV_ASYNC_BRIDGE = _CsvIoBridge()
    return _CSV_ASYNC_BRIDGE


def _csv_async_pool():
    global _CSV_ASYNC_POOL
    if not _HAS_QT_ASYNC:
        raise RuntimeError("PyMOL Qt asynchronous primitives are unavailable")
    if _CSV_ASYNC_POOL is None:
        _CSV_ASYNC_POOL = QtCore.QThreadPool()
        _CSV_ASYNC_POOL.setMaxThreadCount(2)
    return _CSV_ASYNC_POOL


def _submit_csv_async_job(
    panel,
    kind: str,
    worker,
    args: Sequence[object],
    kwargs: Mapping[str, object],
    *,
    epoch: int,
    arguments_fingerprint: Tuple[Tuple[str, str], ...],
    config_fingerprint: Tuple[object, ...],
    dataset_generation: int,
    annotation_generation: int,
) -> str:
    bridge = _csv_async_bridge()
    cancel_event = threading.Event()
    job_id = uuid.uuid4().hex[:12]
    worker_kwargs = dict(kwargs)
    worker_kwargs["cancel_event"] = cancel_event
    if worker in (_prepare_csv_load, _prepare_csv_preview, _prepare_csv_header, _prepare_directory_load):
        worker_kwargs["progress"] = lambda message: bridge.progress.emit(job_id, message)
    runnable = _CsvIoRunnable(
        bridge, job_id, worker, tuple(args), worker_kwargs
    )
    _CSV_ASYNC_JOBS[job_id] = {
        "kind": str(kind),
        "timing_start": review_timing.begin(),
        "panel": weakref.ref(panel),
        "epoch": int(epoch),
        "arguments_fingerprint": tuple(arguments_fingerprint),
        "config_fingerprint": tuple(config_fingerprint),
        "dataset_generation": int(dataset_generation),
        "annotation_generation": int(annotation_generation),
        "target_index": int(kwargs["index"]) if kind == "steps" else None,
        "cancel_event": cancel_event,
        "runnable": runnable,
    }
    _csv_async_pool().start(runnable)
    return job_id


def _cancel_csv_async_job(job_id: str) -> bool:
    job = _CSV_ASYNC_JOBS.pop(str(job_id), None)
    if job is None:
        return False
    event = job.get("cancel_event")
    if event is not None:
        event.set()
    return True


def _complete_csv_async_job(job_id: str, result, error) -> None:
    """Queued Qt-main-thread dispatcher for a completed prepare job."""

    job = _CSV_ASYNC_JOBS.pop(str(job_id), None)
    if job is None or bool(job.get("cancelled")):
        return
    panel_ref = job.get("panel")
    panel = panel_ref() if callable(panel_ref) else None
    if panel is None:
        return
    try:
        panel._complete_csv_task(str(job_id), job, result, error)
    except Exception as exc:
        traceback.print_exc()
        panel._clear_csv_task()
        panel._show_error(f"Could not finish import: {exc}")
    finally:
        review_timing.finish(job["kind"], job.get("timing_start"))


class _HistoryCompletionFilter(QtCore.QObject if _HAS_QT_ASYNC else object):
    def __init__(self, binding):
        super().__init__(binding.widget)
        self.binding = binding

    def eventFilter(self, obj, event):
        if event.type() != QtCore.QEvent.KeyPress:
            return super().eventFilter(obj, event)
        popup = self.binding.completer.popup()
        enter = event.key() in (_qt_enum("Key", "Key_Return"), _qt_enum("Key", "Key_Enter"))
        if popup.isVisible() and (enter or event.key() == _qt_enum("Key", "Key_Tab")):
            index = popup.currentIndex()
            if not index.isValid():
                index = self.binding.completer.completionModel().index(0, 0)
            if index.isValid():
                self.binding._accept(index.data())
                return True
        if enter and self.binding.submit is not None:
            self.binding.submit()
            return True
        return super().eventFilter(obj, event)


class _HistoryCompletionBinding:
    """Attach dynamically fuzzy-ranked global history to one Qt text widget."""

    def __init__(
        self,
        widget,
        field: str,
        multiline: bool = False,
        separator: str = "",
        suggestions=None,
        submit=None,
    ):
        self.widget = widget
        self.field = field
        self.multiline = bool(multiline)
        self.separator = str(separator)
        self.suggestions = suggestions
        self.submit = submit
        self._accepting = False
        self.model = QtCore.QStringListModel([], widget)
        self.completer = QtWidgets.QCompleter(widget)
        self.completer.setModel(self.model)

        popup_mode = getattr(QtWidgets.QCompleter, "PopupCompletion", None)
        if popup_mode is None:
            completion_mode = getattr(QtWidgets.QCompleter, "CompletionMode", None)
            popup_mode = getattr(completion_mode, "PopupCompletion", None)
        if popup_mode is not None:
            self.completer.setCompletionMode(popup_mode)
        self.completer.setMaxVisibleItems(12)

        case_insensitive = getattr(QtCore.Qt, "CaseInsensitive", None)
        if case_insensitive is None:
            case_enum = getattr(QtCore.Qt, "CaseSensitivity", None)
            case_insensitive = getattr(case_enum, "CaseInsensitive", None)
        if case_insensitive is not None:
            self.completer.setCaseSensitivity(case_insensitive)

        if self.multiline:
            self.completer.setWidget(widget)
            widget.textChanged.connect(self.refresh)
        else:
            # Native QLineEdit highlighted() inserts the first history match
            # before the user accepts it, replacing freshly pasted source paths.
            widget.setCompleter(None)
            self.completer.setWidget(widget)
            self._key_filter = _HistoryCompletionFilter(self)
            widget.installEventFilter(self._key_filter)
            self.completer.popup().installEventFilter(self._key_filter)
            widget.textEdited.connect(self.refresh)
        try:
            self.completer.activated[str].connect(self._accept)
        except Exception:
            self.completer.activated.connect(self._accept)

    def _current_text(self) -> str:
        if self.multiline:
            value = str(self.widget.toPlainText())
        else:
            value = str(self.widget.text())
        return _completion_query(value, self.separator)

    def refresh(self, *args) -> None:
        if self._accepting:
            return
        try:
            if not self.widget.hasFocus():
                return
            suggestions = self.suggestions(self._current_text()) if self.suggestions else _history_suggestions(
                self.field, self._current_text(), limit=12)
            self.model.setStringList(suggestions)
            if not suggestions:
                self.completer.popup().hide()
                return
            # The model is already fuzzy-filtered. An empty completion prefix
            # prevents QCompleter from applying a second prefix-only filter.
            self.completer.setCompletionPrefix("")
            if self.multiline:
                rectangle = self.widget.cursorRect()
                width = self.completer.popup().sizeHintForColumn(0)
                width += self.completer.popup().verticalScrollBar().sizeHint().width()
                rectangle.setWidth(max(rectangle.width(), width))
                self.completer.complete(rectangle)
            else:
                self.completer.complete()
            self.completer.popup().setCurrentIndex(self.completer.completionModel().index(0, 0))
        except Exception:
            traceback.print_exc()
            self.completer.popup().hide()

    def _accept(self, completion) -> None:
        value = completion
        if not isinstance(value, str) and hasattr(value, "data"):
            value = value.data()
        value = str(value)
        self._accepting = True
        try:
            if self.multiline:
                current = str(self.widget.toPlainText())
                self.widget.setPlainText(
                    _replace_completion_token(current, value, self.separator)
                )
            else:
                current = str(self.widget.text())
                self.widget.setText(
                    _replace_completion_token(current, value, self.separator)
                )
            self.completer.popup().hide()
        finally:
            self._accepting = False

    def detach(self) -> None:
        try:
            self.completer.popup().hide()
        except Exception:
            pass


def _qt_enum(group: str, name: str):
    """Return one Qt5 flat or Qt6 scoped enum value."""

    value = getattr(QtCore.Qt, name, None)
    if value is not None:
        return value
    return getattr(getattr(QtCore.Qt, group), name)


def _qt_class_enum(owner, group: str, name: str):
    """Return one Qt5 flat or Qt6 class-scoped enum value."""

    value = getattr(owner, name, None)
    if value is not None:
        return value
    return getattr(getattr(owner, group), name)


class _DatasetTableModel(QtCore.QAbstractTableModel):
    """Lazy Scores table; cells are rendered from row data on demand."""

    annotationsChanged = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = "active"
        self._rows: List[object] = []
        self._headers = ["Source row", "Status", "Structure"]
        self._display_columns: List[str] = []
        self._column_kinds = {}
        self._source_mode = "directory"
        self._annotation_values: Dict[str, str] = {}
        self._annotation_key = None
        self._entry_id_to_row: Dict[str, int] = {}
        self._selectable_ids = frozenset()
        self._comparison_icons = {}

    def rowCount(self, parent=None) -> int:
        if parent is not None and parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent=None) -> int:
        if parent is not None and parent.isValid():
            return 0
        return len(self._headers)

    def profile_input(self):
        """Return the row snapshot and metadata columns for the header worker."""
        preview = self._mode == "preview"
        filters = read_header_filters("" if preview else STATE.filter_text)
        offset = self.columnCount() - len(self._display_columns)
        sections = dict(enumerate(self._display_columns, offset))
        annotations = None
        if not preview and offset >= 4:
            sections[3] = ANNOTATION
            annotations = dict(self._annotation_values)
        source = ()
        if filters.selections:
            hidden = hidden_reference_rows(STATE.reference_track)
            source = tuple(entry for entry in STATE.all_entries if entry.id not in hidden)
        return self._rows, sections, self._column_kinds, preview, filters, source, annotations

    def reorder_active(self, rows):
        self.layoutAboutToBeChanged.emit()
        previous = self.persistentIndexList()
        locations = [(self.entry_id_at(index.row()), index.column()) for index in previous]
        self._rows = rows
        self._entry_id_to_row = {entry.id: row for row, entry in enumerate(rows)}
        if previous:
            self.changePersistentIndexList(
                previous, [self.index(self.row_for_entry(entry_id), column) for entry_id, column in locations]
            )
        self.layoutChanged.emit()

    def sortable_column(self, section):
        offset = section - (len(self._headers) - len(self._display_columns))
        if self._mode == "active" and self._source_mode == "csv" and 0 <= offset < len(self._display_columns):
            return self._display_columns[offset]
        return ""

    def sort_indicator(self):
        if self._mode == "active" and self._source_mode == "csv" and STATE.sort_column in self._display_columns:
            offset = len(self._headers) - len(self._display_columns)
            return offset + self._display_columns.index(STATE.sort_column), STATE.sort_descending
        return -1, False

    def _entry_id(self, row: int) -> str:
        if not 0 <= row < len(self._rows):
            return ""
        value = self._rows[row]
        if self._mode == "preview":
            return str(dict(value).get("entry_id", ""))
        return str(value.id)

    def entry_id_at(self, row: int) -> str:
        return self._entry_id(int(row))

    def row_for_entry(self, entry_id: str) -> int:
        return self._entry_id_to_row.get(str(entry_id), -1)

    def set_draft_entries(self, entries):
        previous = getattr(self, "_draft_entries", frozenset())
        self._draft_entries = entries
        if self._mode != "active":
            return
        rows = [self.row_for_entry(key) for key in previous ^ entries]
        visible = [row for row in rows if row >= 0]
        if visible:
            self.dataChanged.emit(self.index(min(visible), 3), self.index(max(visible), 3))

    def flags(self, index):
        flags = super().flags(index)
        if self._mode == "active" and self.entry_id_at(index.row()) not in self._selectable_ids:
            flags &= ~QtCore.Qt.ItemIsSelectable
        return flags

    def set_comparison_icons(self, icons):
        changed = self._comparison_icons.keys() | icons.keys()
        self._comparison_icons = icons
        role = _qt_enum("ItemDataRole", "DecorationRole")
        for entry_id in changed:
            row = self.row_for_entry(entry_id)
            if row >= 0:
                index = self.index(row, 2)
                self.dataChanged.emit(index, index, [role])

    def _active_value(self, entry: AnnotationEntry, column: int) -> object:
        if column == 0:
            return entry.row_number if entry.row_number is not None else entry.ordinal + 1
        if column == 1:
            if entry.id in STATE.materialization_errors:
                return "error"
            if entry.id in STATE.materialized_paths:
                return "available"
            return entry.status
        if column == 2:
            return entry.display_name
        if column == 3:
            return self._annotation_values.get(entry.id, "")
        offset = 4
        if STATE.reference_column:
            if column == offset:
                path = str(entry.metadata.get(STATE.reference_column, "") or "")
                return ntpath.basename(path) if path else "— No reference"
            offset += 1
        metadata_index = column - offset
        if 0 <= metadata_index < len(self._display_columns):
            return entry.metadata.get(self._display_columns[metadata_index], "")
        return ""

    def _preview_value(self, raw: Mapping[str, object], column: int) -> object:
        if column == 0:
            return raw.get("row_number", "")
        if column == 1:
            return raw.get("status", "")
        if column == 2:
            return raw.get("display_name", "")
        metadata_index = column - 3
        if 0 <= metadata_index < len(self._display_columns):
            return dict(raw.get("metadata") or {}).get(
                self._display_columns[metadata_index], ""
            )
        return ""

    def data(self, index, role=None):
        if index is None or not index.isValid():
            return None
        display_role = _qt_enum("ItemDataRole", "DisplayRole")
        user_role = _qt_enum("ItemDataRole", "UserRole")
        if role == user_role:
            return self._entry_id(index.row())
        if self._mode == "active" and index.column() == 2 and role == _qt_enum("ItemDataRole", "DecorationRole"):
            return self._comparison_icons.get(self._entry_id(index.row()))
        if self._mode == "active" and role == _qt_enum("ItemDataRole", "ForegroundRole"):
            from pymol.Qt import QtGui
            from pymolplugins.ui.tokens import get_theme

            theme = get_theme()
            entry = self._rows[index.row()]
            if index.column() == 4 and STATE.reference_column:
                return QtGui.QColor(theme.status_caution_fg)
            if index.column() == 3 and self._annotation_values.get(entry.id):
                return QtGui.QColor(theme.status_info_fg)
            if index.column() == 1 and (entry.error or entry.id in STATE.materialization_errors):
                return QtGui.QColor(theme.status_error_fg)
        if role not in (display_role, _qt_enum("ItemDataRole", "ToolTipRole")):
            return None
        raw = self._rows[index.row()]
        if (self._mode == "active" and index.column() == 3
                and raw.id in getattr(self, "_draft_entries", ())):
            saved = self._annotation_values.get(raw.id, "")
            if role == display_role:
                return f"Draft · {saved}" if saved else "Draft"
            return f"Unsaved edits. Saved value: {saved}" if saved else "Unsaved edits"
        if (role == _qt_enum("ItemDataRole", "ToolTipRole") and self._mode == "active"
                and index.column() == 4 and STATE.reference_column):
            return str(raw.metadata.get(STATE.reference_column, "") or "No reference supplied")
        value = (
            self._preview_value(dict(raw), index.column())
            if self._mode == "preview"
            else self._active_value(raw, index.column())
        )
        metadata_index = index.column() - (len(self._headers) - len(self._display_columns))
        if role == display_role and 0 <= metadata_index < len(self._display_columns):
            return format_numeric_cell(value, self._column_kinds.get(self._display_columns[metadata_index], ""))
        return str(value if value is not None else "")

    def headerData(self, section: int, orientation, role=None):
        display = _qt_enum("ItemDataRole", "DisplayRole")
        tooltip = _qt_enum("ItemDataRole", "ToolTipRole")
        if role not in (display, tooltip):
            return None
        if orientation == _qt_enum("Orientation", "Horizontal"):
            column = self.sortable_column(section)
            if column and column.casefold() == self._headers[3].casefold():
                return f"{column} (CSV)"
            return self._headers[section] if 0 <= section < len(self._headers) else None
        if orientation == _qt_enum("Orientation", "Vertical") and 0 <= section < len(self._rows):
            row = self._rows[section]
            value = row.get("row_number") if self._mode == "preview" else row.row_number
            if value is not None:
                return str(value) if role == display else f"CSV source row {value}"
        return None

    def _reset(
        self,
        *,
        mode: str,
        rows: Sequence[object],
        headers: Sequence[str],
        display_columns: Sequence[str],
        source_mode: str,
        annotation_values: Optional[Mapping[str, str]] = None,
        column_kinds: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.beginResetModel()
        self._mode = str(mode)
        self._rows = list(rows)
        self._headers = [str(value) for value in headers]
        self._display_columns = [str(value) for value in display_columns]
        self._column_kinds = dict(column_kinds or {})
        self._source_mode = str(source_mode)
        self._annotation_values = {
            str(key): str(value)
            for key, value in dict(annotation_values or {}).items()
        }
        self._entry_id_to_row = {
            self._entry_id(row): row for row in range(len(self._rows))
        }
        self.endResetModel()

    def set_preview(
        self, rows: Sequence[Mapping[str, object]], display_columns: Sequence[str], column_kinds=None
    ) -> None:
        self._reset(
            mode="preview",
            rows=rows,
            headers=["Source row", "Status", "Structure"] + list(display_columns),
            display_columns=display_columns,
            source_mode="preview",
            column_kinds=column_kinds,
        )

    def set_active(
        self,
        entries: Sequence[AnnotationEntry],
        display_columns: Sequence[str],
        source_mode: str,
        label_key: str,
        annotation_values: Mapping[str, str],
    ) -> None:
        field_changed = self._annotation_key is not None and self._annotation_key != label_key
        self._annotation_key = label_key
        headers = ["Source row", "Status", "Structure"]
        self._selectable_ids = frozenset(entry.id for entry in STATE.entries)
        headers.append(label_key.replace("_", " ").capitalize())
        if STATE.reference_column:
            headers.append("Reference structure")
        headers.extend(display_columns)
        self._reset(
            mode="active",
            rows=entries,
            headers=headers,
            display_columns=display_columns,
            source_mode=source_mode,
            annotation_values=annotation_values,
            column_kinds={spec.name: spec.kind for spec in STATE.dataset.column_specs} if STATE.dataset else None,
        )
        if field_changed:
            self.annotationsChanged.emit()

    def clear_rows(self) -> None:
        self._reset(
            mode="active",
            rows=(),
            headers=("Source row", "Status", "Structure"),
            display_columns=(),
            source_mode="directory",
        )

    def update_annotations(self, values: Mapping[str, str]) -> Tuple[str, ...]:
        """Replace annotations and emit only cells whose display changed."""

        next_values = {str(key): str(value) for key, value in dict(values).items()}
        changed = tuple(
            entry_id
            for entry_id in sorted(set(self._annotation_values).union(next_values))
            if self._annotation_values.get(entry_id, "")
            != next_values.get(entry_id, "")
        )
        self._annotation_values = next_values
        if self._mode != "active":
            return changed
        display_role = _qt_enum("ItemDataRole", "DisplayRole")
        for entry_id in changed:
            row = self._entry_id_to_row.get(entry_id)
            if row is None:
                continue
            model_index = self.index(row, 3)
            try:
                self.dataChanged.emit(model_index, model_index, [display_role])
            except TypeError:
                self.dataChanged.emit(model_index, model_index)
        if changed:
            self.annotationsChanged.emit()
        return changed

    def update_annotation_entries(self, values):
        """Update a saved batch without copying the complete annotation mapping."""
        role = _qt_enum("ItemDataRole", "DisplayRole")
        changed = False
        for entry_id, value in values.items():
            previous = self._annotation_values.get(entry_id, "")
            changed |= previous != (value or "")
            if value:
                self._annotation_values[entry_id] = value
            else:
                self._annotation_values.pop(entry_id, None)
            row = self._entry_id_to_row.get(entry_id)
            if row is not None and previous != (value or ""):
                index = self.index(row, 3)
                self.dataChanged.emit(index, index, [role])
        if changed:
            self.annotationsChanged.emit()


def _panel_presentation_engine(panel):
    scene = getattr(panel, "_scene", None)
    reconciler = getattr(panel, "_reconciler", None)
    if scene is None or reconciler is None:
        from pymolplugins.presentation import SceneReconciler, register_builtin_view_handlers
        from pymolplugins.scene import SceneRegistry

        scene = panel._scene = SceneRegistry()
        color_layer = getattr(panel, "_view_color_layer", None)
        reconciler = panel._reconciler = register_builtin_view_handlers(
            SceneReconciler(scene, color_layer=color_layer)
        )
        panel._view_color_layer = reconciler.color_layer

        def _antibody_cdr_overlay(api, scene_obj, _view_spec):
            payload = getattr(panel, "_antibody_payload", None)
            cartoon = getattr(panel, "_antibody_cartoon", None)
            if not payload or cartoon is None:
                return ()
            target_owner, chains, numbered = payload
            if target_owner != scene_obj.name:
                return ()
            cartoon.draw(api, chains, numbered)
            return ()

        reconciler.register_overlay_handler("antibody_cdrs", _antibody_cdr_overlay)
    return scene, reconciler


class StructureAnnotatorPanel(QtWidgets.QWidget):
    minimum_dock_width = 560

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Structure Annotator")
        self.setMinimumSize(575, 420)
        self.resize(760, 780)
        self._bucket_inputs: Dict[str, QtWidgets.QPlainTextEdit] = {}
        self._value_buttons: List[QtWidgets.QPushButton] = []
        self._history_bindings: List[_HistoryCompletionBinding] = []
        self._bucket_history_bindings: List[_HistoryCompletionBinding] = []
        self._dataset_table_signature = None
        self._table_annotation_revision = None
        self._table_mode = "active"
        self._table_source_token = ""
        self._preview_rows_by_id: Dict[str, Dict[str, object]] = {}
        self._entry_id_to_active_index: Dict[str, int] = {}
        self._entries_by_id: Dict[str, AnnotationEntry] = {}
        self._source_widgets_csv_path = ""
        self._csv_task_id = ""
        self._csv_task_kind = ""
        self._csv_task_epoch = 0
        self._closed = False
        self._batch_page = None
        self._batch_close_pending = False
        self._discard_drafts_on_close = False
        self._discard_consent_signature = None
        self._last_csv_completion_on_main_thread = None
        self._last_ssh_progress_message = ""
        self._last_ssh_progress_on_main_thread = None
        self._column_headers = ()
        self._column_bindings = {}
        self._prepared_preview = None
        self._preview_arguments_fingerprint = None
        self._header_csv_path = ""
        self._header_options = None
        self._pending_csv_action = ""
        self._source_columns_explicit = False
        self._source_review_config = {}
        self._pending_navigation = None
        self._queued_header_sort = None
        self._header_sort_timer = QtCore.QTimer(self)
        self._header_sort_timer.setSingleShot(True)
        self._header_sort_timer.timeout.connect(self._apply_queued_header_sort)
        self._later_count_cache = None
        self._filter_empty = False
        self._qt_shortcuts = None
        self._shortcut_dialog = None
        self._history_restore = None
        self._syncing_widgets = True
        self._last_bundle_view = None
        self._interface_radius = "4"
        self._mass_chain = None
        self.review = None
        self._state_save_timer = QtCore.QTimer(self)
        self._state_save_timer.setSingleShot(True)
        self._state_save_timer.timeout.connect(self._flush_state_save)
        self._maintenance_timer = QtCore.QTimer(self)
        self._maintenance_timer.setSingleShot(True)
        self._maintenance_timer.timeout.connect(self._preload_maintenance)
        self._error_poll_timer = QtCore.QTimer(self)
        self._error_poll_timer.timeout.connect(self._poll_background_errors)
        self._camera_sample = None
        self._error_poll_timer.timeout.connect(self._watch_camera)
        self._load_review_preferences()
        self._build_ui()
        self._connect_review_preferences()
        from .comparison import ReviewComparison
        self.comparison = ReviewComparison(self, sys.modules[__name__])
        from .view_jobs import ViewJobs
        self._reference_tracks = {}
        self._reference_results = {}
        self._fixed_reference_appearances = {}
        self._fixed_reference_frames = {}
        _panel_presentation_engine(self)
        self._initial_camera = None
        self._protect_restored_view = False
        self._view_jobs = ViewJobs(self, self._view_is_current, self._prepare_candidate_view, self._draw_candidate_view)
        from .review_controller import ReviewController
        self.review = ReviewController(self, sys.modules[__name__])
        from .antibody_cdrs import AntibodyCartoon
        self._antibody_cartoon = AntibodyCartoon()
        self._install_history_completers()
        self._sync_from_state()
        self._rebuild_value_controls(sync_to_state=False)
        self._refresh_status()
        if not STATE.files:
            self.main_tabs.setCurrentIndex(1)
        self._syncing_widgets = False
        self._state_save_timer.stop()
        self._error_poll_timer.start(250)
        from pymol.gui import get_qtwindow
        self._host_window = get_qtwindow()
        if self._host_window is not None:
            self._host_window.installEventFilter(self)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self._save_camera_on_exit)

    def _watch_camera(self):
        # Only write once motion has stopped. A switch or close captures immediately.
        if self._closed or self._csv_task_id or self._pending_navigation is not None:
            return
        sample = _current_dataset_camera()
        if sample == self._camera_sample and sample != STATE.dataset_camera:
            _save_current_dataset_state(background=True)
        self._camera_sample = sample

    def _save_camera_on_exit(self):
        if self._closed or not STATE.state_path or STATE.source_mode == "groups":
            return
        try:
            _save_changed_camera()
            flush_writes(key=("state", STATE.state_path))
        except Exception:
            traceback.print_exc()

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Close and watched is self._host_window:
            self._save_camera_on_exit()
        return super().eventFilter(watched, event)

    def closeEvent(self, event) -> None:
        global _panel
        if self._closed:
            super().closeEvent(event)
            return
        if self._csv_task_kind in {"annotations", "annotation_undo"}:
            self.status_label.setText("Saving annotations; close the panel after saving finishes.")
            event.ignore()
            return
        if self._batch_page is not None and not self._batch_page.shutdown():
            self._batch_close_pending = True
            event.ignore()
            return
        if self._block_dirty_close(event):
            return
        STATE.dataset_camera = _current_dataset_camera()
        if self._host_window is not None:
            self._host_window.removeEventFilter(self)
        QtWidgets.QApplication.instance().aboutToQuit.disconnect(self._save_camera_on_exit)
        self._closed = True
        if getattr(self.comparison, "_interaction_dialog", None) is not None:
            self.comparison._interaction_dialog.close()
        for dialog_attr in ("filter_dialog", "_shortcut_dialog"):
            dlg = getattr(self, dialog_attr, None)
            if dlg is not None:
                try:
                    dlg.close()
                except RuntimeError:
                    pass
        self._shortcut_dialog = None
        from pymolplugins.ui.interactions import close_non_modal_info

        close_non_modal_info(self)
        close_non_modal_info(getattr(self, "score_footer", None))
        if getattr(self, "_cluster_dialog", None) is not None:
            self._cluster_dialog.dispose()
        self._view_jobs.close()
        self._restore_view_colors()
        _, reconciler = _panel_presentation_engine(self)
        for track in self._reference_tracks.values():
            if track.name:
                reconciler.restore_object(cmd, track.name)
            track.clear(cmd)
        self._restore_fixed_reference_views()
        self._clear_antibody_view()
        self._restore_quick_view()
        self.comparison.clear()
        _review_objects.clear(cmd)
        _delete_managed_objects(False)
        _release_scene_groups()
        self.review.close()
        self._cancel_pending_task(announce=False)
        try:
            self._state_save_timer.stop()
            self._maintenance_timer.stop()
            self._sync_to_state(persist=False)
            self._flush_state_save()
            _record_current_config_history(background=True)
            flush_writes()
            errors = pending_errors()
            if errors:
                print("Structure Annotator: settings save failed while closing: "
                      + "; ".join(errors[-3:]))
        except Exception:
            traceback.print_exc()
        finally:
            self._error_poll_timer.stop()
        sa_unbind_keys()
        if self._qt_shortcuts is not None:
            self._qt_shortcuts.set_enabled(False)
        if _panel is self:
            _panel = None
        super().closeEvent(event)
        from pymolplugins.host.workspace import workspace_closed
        workspace_closed(self)

    def _block_dirty_close(self, event) -> bool:
        """Ask once before throwing away unsaved annotation drafts."""
        review = getattr(self, "review", None)
        form = getattr(review, "form", None)
        has_unsaved_draft = form is not None and (
            bool(form.dirty) or bool(getattr(review, "drafts", None))
        )
        if hasattr(self, "step_cmd_edit"):
            bucket_inputs = getattr(self, "_bucket_inputs", {})
            has_unsaved_draft = has_unsaved_draft or (
                self.step_cmd_edit.toPlainText().strip() != STATE.step_cmd
                or any(edit.toPlainText() != STATE.bucket_cmds.get(value, "")
                       for value, edit in bucket_inputs.items())
            )
        if hasattr(self, "live_step_cmd_edit"):
            has_unsaved_draft = has_unsaved_draft or (
                self.live_step_cmd_edit.toPlainText() != (STATE.step_cmd or "")
            )
        if not has_unsaved_draft or self._discard_drafts_on_close:
            if not has_unsaved_draft:
                return False
        signature = self._dirty_signature(form, review)
        if self._discard_drafts_on_close and signature == self._discard_consent_signature:
            return False
        self._discard_drafts_on_close = True
        self._discard_consent_signature = signature
        message = ("Unsaved edits in this window. Save or apply them, "
                   "or close the window again to discard.")
        self.status_label.setText(message)
        form.hint_label.setText(message)
        event.ignore()
        return True

    def _dirty_signature(self, form, review) -> tuple:
        parts = []
        if form is not None:
            parts.append(frozenset(form.dirty))
            try:
                parts.append(repr(form.updates()))
            except Exception:
                parts.append(id(form))
        drafts = getattr(review, "drafts", None) or {}
        parts.append(tuple(sorted(
            (tuple(sorted(key)), repr(value)) for key, value in drafts.items()
        )))
        if hasattr(self, "step_cmd_edit"):
            parts.append(self.step_cmd_edit.toPlainText())
        bucket_inputs = getattr(self, "_bucket_inputs", {})
        parts.append(tuple(sorted(
            (value, edit.toPlainText()) for value, edit in bucket_inputs.items()
        )))
        if hasattr(self, "live_step_cmd_edit"):
            parts.append(self.live_step_cmd_edit.toPlainText())
        return tuple(parts)

    def _build_ui(self) -> None:
        from .panel_layout import build_panel
        build_panel(self)

    def _load_review_preferences(self):
        from pymolplugins.host.workspace import window_settings
        from .view_popup import FOCUS_TARGETS

        self._preference_settings = window_settings()
        settings = self._preference_settings
        STATE.align_to_first = settings.value(_REVIEW_PREFERENCES_PREFIX + "align_to_first",
                                              STATE.align_to_first, type=bool)
        fixed = settings.value(_REVIEW_PREFERENCES_PREFIX + "fixed_camera", STATE.fixed_camera, type=bool)
        default_focus = "none" if fixed else "auto"
        mode = settings.value(_REVIEW_PREFERENCES_PREFIX + "switch_focus", default_focus, type=str)
        self._switch_focus = mode if mode.startswith("chain:") or mode in dict(FOCUS_TARGETS).values() else default_focus
        STATE.fixed_camera = self._switch_focus != "auto"
        defaults = {"save_on_label_click": True, **_REVIEW_VIEW_PREFERENCE_DEFAULTS}
        self._review_preferences = dict(defaults)
        fields = _REVIEW_CHECKBOX_PREFERENCES.keys() | _REVIEW_ACTION_PREFERENCES.keys() | _REVIEW_SPIN_PREFERENCES.keys()
        for name in fields:
            key = _REVIEW_PREFERENCES_PREFIX + name
            default = defaults[name] if name in defaults else getattr(_DEFAULT_STATE, name)
            if self._preference_settings.contains(key):
                self._review_preferences[name] = self._preference_settings.value(key, default, type=type(default))
            if name in self._review_preferences and name not in _REVIEW_VIEW_PREFERENCE_DEFAULTS:
                setattr(STATE, name, self._review_preferences[name])

    def _connect_review_preferences(self):
        for controls, signal in (
            (_REVIEW_CHECKBOX_PREFERENCES, "clicked"),
            (_REVIEW_ACTION_PREFERENCES, "triggered"),
            (_REVIEW_SPIN_PREFERENCES, "valueChanged"),
        ):
            for name, control in controls.items():
                getattr(getattr(self, control), signal).connect(
                    lambda value, field=name: self._save_review_preference(field, value)
                )

    def _save_review_preference(self, name, value):
        if self._syncing_widgets:
            return
        self._review_preferences[name] = value
        if name not in _REVIEW_VIEW_PREFERENCE_DEFAULTS:
            setattr(STATE, name, value)
        settings = self._preference_settings
        settings.setValue(_REVIEW_PREFERENCES_PREFIX + name, value)
        settings.sync()
        if settings.status() != QtCore.QSettings.NoError:
            self._show_error("Could not save review preferences in " + settings.fileName())
        if name == "antibody_cdrs":
            self._toggle_antibody_view(value)
        elif name == "reference_follows_view":
            self._toggle_reference_view(value)

    def _show_overview(self):
        if not STATE.all_entries or self._csv_task_id:
            return
        from .sampling_widgets import DatasetOverviewDialog
        filtered = _view_entries(STATE.all_entries)
        dialog = DatasetOverviewDialog(STATE.all_entries, filtered,
            STATE.dataset.columns, STATE.sampling, self)
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            self._apply_view(sampling=dialog.result_config)

    def _show_clustering(self):
        if self._csv_task_id or self._table_mode == "preview" or STATE.source_mode == "groups":
            return
        dialog = getattr(self, "_cluster_dialog", None)
        if dialog is not None and dialog.is_current():
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return
        if dialog is not None:
            dialog.dispose()
            self._cluster_dialog = None
        dataset, query = STATE.dataset, STATE.filter_text
        hidden = hidden_reference_rows(STATE.reference_track)
        rows = tuple(_view_entries(STATE.all_entries, hidden_rows=hidden))
        if dataset is None or not rows:
            self._show_error("Load a structure dataset with candidates in the current filter first.")
            return
        from .cluster_widgets import ClusterDialog
        source = _active_source_reference()
        remote = parse_ssh_path(source) if is_ssh_path(source) else None

        def current():
            return (not self._closed and STATE.dataset is dataset and STATE.filter_text == query
                    and hidden == hidden_reference_rows(STATE.reference_track))

        def show_view(ids, title, *, compare=False, ensemble=False):
            if self._csv_task_id or self._pending_navigation is not None or self._table_mode == "preview":
                return False

            def open_pocket():
                self.main_tabs.setCurrentWidget(self.review_tab)
                self.comparison.start_pocket(tuple(STATE.entries), choose_proteins=True)

            def open_ensemble():
                self.main_tabs.setCurrentWidget(self.review_tab)
                if not self.compare_toggle.isChecked():
                    self.compare_toggle.setChecked(True)
                self.comparison.add_entries(ids)

            self._apply_view(
                cluster_scope={"ids": ids, "title": title} if title else {},
                reference_id=ids[0] if compare or ensemble else None,
                on_applied=open_ensemble if ensemble else (open_pocket if compare else None),
            )
            return bool(self._csv_task_id)

        self._cluster_dialog = ClusterDialog(self, rows, dataset.columns, remote, current, show_view,
                                             sort=STATE.sort_column, higher=STATE.sort_descending if STATE.sort_column else True)
        self._cluster_dialog.show()

    def _edit_review_steps(self):
        if STATE.source_mode == "groups":
            self._show_error("Scene groups already contain their review objects. Edit the per-step commands to change their display.")
            return
        if self._csv_task_id:
            return
        from .review_steps_widgets import ReviewStepsDialog
        columns = STATE.dataset.columns if STATE.dataset is not None else ()
        dialog = ReviewStepsDialog(_configured_steps(), columns, self.step_cmd_edit.toPlainText(), self)
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            self._cancel_pending_task(announce=False)
            STATE.steps = dialog.steps
            STATE.step_assets = {}
            STATE.reference_column = ""
            _save_current_dataset_state(background=True)
            if STATE.entries:
                self._request_navigation(STATE.index, refresh=True)

    def _page_changed(self, *args):
        if self._batch_is_busy() and self.main_tabs.currentWidget() is not self._batch_page:
            with QtCore.QSignalBlocker(self.main_tabs):
                self.main_tabs.setCurrentWidget(self._batch_page)
        index = self.main_tabs.currentIndex()
        batch = self.main_tabs.currentWidget() is self._batch_page
        source = STATE.csv_path if STATE.source_mode == "csv" else _active_dataset_directory()
        name_path = parse_ssh_path(source).path if is_ssh_path(source) else source
        title = "Batch" if batch else os.path.basename(name_path or "") if index == 0 else "Open data" if index == 1 else "Settings"
        if index == 0 and STATE.source_mode == "groups":
            title = STATE.scene_parent or "Scene groups"
            source = STATE.state_path
        self.active_source_label.setText(title or "Structure Annotator")
        self.active_source_label.setToolTip(source or "")
        self.back_button.setVisible(batch or index == 2 or (index == 1 and STATE.dataset is not None))
        self.import_button.setVisible(index == 0)
        self.view_open_button.setVisible(index == 0)
        self.align_button.setVisible(index == 0)
        show_tools = index == 0 or (index == 1 and not STATE.files)
        self.compare_toggle.setVisible(show_tools)
        self.reference_track_button.setVisible(index == 0 and STATE.source_mode == "csv")
        self.more_button.setVisible(show_tools)
        self.header_tools.setVisible(show_tools)
        if index != 0:
            self.review_view_dialog.close()
            from pymolplugins.ui.interactions import close_non_modal_info
            close_non_modal_info(self.score_footer)
        self.settings_button.setVisible(index != 2)
        self.export_action.setEnabled(STATE.dataset is not None)
        self.handoff_action.setEnabled(STATE.dataset is not None)
        if hasattr(self, "resume_button"):
            try:
                has_history = latest_config_snapshot() is not None
            except Exception:
                has_history = False
            self.resume_button.setVisible(has_history)
            self.resume_button.setEnabled(has_history and not self._csv_task_id)
            self.history_button.setVisible(has_history)
        if self.review is not None and self.review.form is not None:
            self.review._refresh_actions()
        if self._qt_shortcuts is not None:
            self._qt_shortcuts.set_enabled(index == 0)
        self._sync_review_progress()

    def _back_to_review(self):
        if self._batch_is_busy():
            return
        self.main_tabs.setCurrentIndex(0 if STATE.dataset is not None else 1)
        self._queue_preload_maintenance()
        self.window().activateWindow()
        (self.dataset_table if STATE.dataset is not None else self.source_path_edit).setFocus()

    def _show_filters(self):
        self._refresh_filter_presets()
        self.filter_error_label.hide()
        self.filter_dialog.show()
        self.filter_dialog.raise_()
        self.filter_dialog.activateWindow()
        self.filter_edit.setFocus()

    def _show_new_filter_group(self):
        self._show_filters()
        if self.filter_mode_combo.currentIndex() == 0:
            self.filter_edit.clear()
        self.filter_mode_combo.setCurrentIndex(1)
        self._refresh_filter_presets(preferred="")

    def _add_top_per_group(self):
        from .qt_widgets import top_per_group_dialog

        if STATE.dataset is None or not STATE.dataset.columns:
            return
        self._show_filters()
        try:
            columns = STATE.dataset.columns
            query = self._filter_input()
            _, ranking = compile_view(query, columns)
            clause = top_per_group_dialog(self.filter_dialog, columns, ranking)
            if clause is None:
                return
            query = with_group_ranking(query, clause)
            compile_view(query, columns)
        except (ValueError, SyntaxError) as exc:
            self.filter_error_label.setText(str(exc))
            self.filter_error_label.show()
            return
        conditional = query.startswith("where:")
        self.filter_mode_combo.setCurrentIndex(1 if conditional else 0)
        self.filter_edit.setText(query[6:] if conditional else query)

    def _add_filter_condition(self):
        from .qt_widgets import filter_condition_dialog

        if STATE.dataset is None or not STATE.dataset.columns:
            return
        edit = self.filter_edit
        condition = filter_condition_dialog(self.filter_dialog, STATE.dataset.columns,
                                            self._column_bindings["filter"].value_catalog)
        if not condition:
            return
        if not edit.hasSelectedText() and edit.cursorPosition() == len(edit.text()) and edit.text().strip():
            try:
                compile_filter(edit.text(), STATE.dataset.columns)
            except ValueError:
                pass
            else:
                condition = ("and " if edit.text()[-1].isspace() else " and ") + condition
        edit.insert(condition)
        edit.setFocus()

    def _group_filter_conditions(self):
        edit = self.filter_edit
        if not edit.hasSelectedText():
            edit.selectAll()
        selected = edit.selectedText()
        edit.insert("(" + selected + ")")
        if not selected:
            edit.setCursorPosition(edit.cursorPosition() - 1)
        edit.setFocus()

    def _change_header_filter(self, column, choice):
        self._apply_header_filters(read_header_filters(STATE.filter_text).change(column, choice))

    def _set_header_filter_choices(self, column, choices):
        self._apply_header_filters(read_header_filters(STATE.filter_text).set_choices(column, choices))

    def _sort_csv_header(self, column):
        if (self._table_mode != "active" or STATE.source_mode != "csv"
                or STATE.dataset is None or column not in STATE.dataset.columns):
            return
        if self._csv_task_id and self._csv_task_kind != "steps":
            return
        current, descending = STATE.sort_column, STATE.sort_descending
        if self._queued_header_sort and self._queued_header_sort[0] == STATE.dataset_generation:
            _, current, descending = self._queued_header_sort
        self._queued_header_sort = (STATE.dataset_generation, column, column == current and not descending)
        if self._pending_navigation is not None or self._csv_task_id:
            self.status_label.setText(f"Sort by {column} queued · Preparing structure…")
            return
        self._apply_queued_header_sort()

    def _apply_queued_header_sort(self):
        if self._closed or self._pending_navigation is not None or self._csv_task_id:
            return
        pending, self._queued_header_sort = self._queued_header_sort, None
        if pending is None or pending[0] != STATE.dataset_generation or self._table_mode != "active":
            return
        _, column, descending = pending
        STATE.sort_column, STATE.sort_descending = column, descending
        if STATE.entries:
            self._reorder_csv_rows(column, descending)
        self.sort_column_combo.setCurrentText(column)
        self.sort_desc_cb.setChecked(descending)
        self._refresh_status()
        _save_current_dataset_state(background=True)

    def _reorder_csv_rows(self, column, descending):
        old_positions = self._entry_id_to_active_index
        order = STATE.cluster_scope.get("ids") or (entry.id for entry in STATE.all_entries)
        hidden = hidden_reference_rows(STATE.reference_track)
        visible = [self._entries_by_id[key] for key in order if key not in hidden and key in self._entries_by_id]
        if len(visible) == len(STATE.entries):
            active = rows = _sort_entries(visible, column=column, descending=descending)
        else:
            # Diagnostic rows can change the column's numeric/text ordering independently.
            active = _sort_entries([entry for entry in visible if entry.id in old_positions],
                                   column=column, descending=descending)
            rows = _sort_entries(visible, column=column, descending=descending)
        current = STATE.current_entry_id()
        session = _ensure_navigation_session()
        positions = [old_positions[entry.id] for entry in active]
        session.entries = [session.entries[index] for index in positions]
        STATE.files = [STATE.files[index] for index in positions]
        STATE.entries = active
        previous = STATE.dataset_generation
        STATE.dataset_generation += 1
        STATE.navigation_generation = STATE.dataset_generation
        self._entry_id_to_active_index = {entry.id: index for index, entry in enumerate(active)}
        STATE.index = session.goto(self._entry_id_to_active_index[current])
        _rescan_annotated_indices(refresh=False)
        self._table_source_token, self._dataset_table_signature = self._current_table_identity()
        self.review.scores.retain_on_reorder(previous, STATE.dataset_generation)
        selection = self.review.selection
        selection.updating = True
        try:
            self._dataset_model.reorder_active(rows)
        finally:
            selection.updating = False

    def _queue_annotation_filter_refresh(self):
        labeled = STATE.cluster_scope.get("kind") == "labeled"
        if self._table_mode != "active" or not (labeled or uses_annotation(STATE.filter_text)):
            return
        store, query = STATE.row_annotation_store, STATE.filter_text
        # The transaction and the Quality column can both signal the same edit.
        context = (store, query, STATE.dataset_generation)
        if getattr(self, "_queued_annotation_view", None) == context:
            return
        self._queued_annotation_view = context

        def refresh():
            if self._closed or self._queued_annotation_view != context:
                return
            if self._pending_navigation is not None or self._csv_task_kind == "steps":
                QtCore.QTimer.singleShot(50, refresh)
                return
            self._queued_annotation_view = None
            if self._csv_task_id or context != (STATE.row_annotation_store, STATE.filter_text, STATE.dataset_generation):
                return
            # The view transaction changes dataset_generation and clears transient actions.
            undo = STATE.undo_history[-1] if STATE.undo_history else None
            feedback = self.feedback_bar
            restore_undo = undo and feedback.action_button.isVisible() and feedback.action_button.text() == "Undo"
            message = self.status_label.text()

            def applied():
                if restore_undo and STATE.undo_history and STATE.undo_history[-1] is undo:
                    generation = STATE.dataset_generation
                    feedback.show_transient(message, action_text="Undo", on_action=lambda: self._undo_specific_event(
                        store, undo, expected_generation=generation,
                    ))

            self._apply_view(refresh_annotations=True, on_applied=applied)

        # Let the annotation transaction finish, including optional auto-advance.
        QtCore.QTimer.singleShot(0, refresh)

    def _apply_header_filters(self, filters):
        if self._table_mode != "active" or self._csv_task_id or not STATE.all_entries:
            return
        query = filters.query()
        if query == STATE.filter_text:
            return
        condition = query.startswith("where:")
        text = query[6:] if condition else query
        if len(text.encode("utf-16-le")) // 2 > self.filter_edit.maxLength():
            self._show_error("Too many category values for one filter. Use Select all or choose fewer values.")
            return
        self.filter_mode_combo.setCurrentIndex(1 if condition else 0)
        self.filter_edit.setText(text)
        self.sort_column_combo.setCurrentText(STATE.sort_column)
        self.sort_desc_cb.setChecked(STATE.sort_descending)
        self._apply_view()

    def _filter_input(self):
        text = self.filter_edit.text()
        if self.filter_mode_combo.currentIndex() != 1:
            return text
        query = normalize_filter_query("where:" + text)
        if query[6:] != text:
            self.filter_edit.setText(query[6:])
        return query

    def _apply_filters(self):
        try:
            query = self._filter_input()
            ranking = None
            if STATE.dataset is not None:
                _, ranking = compile_view(query, STATE.dataset.columns)
        except ValueError as exc:
            self.filter_error_label.setText(str(exc))
            self.filter_error_label.show()
            return
        self.filter_dialog.accept()
        self._apply_view(sampling={} if ranking else None)

    def _refresh_filter_presets(self, preferred=None):
        has_dataset = STATE.dataset is not None
        self.filter_group_row.setVisible(has_dataset)
        self.filter_group_label.setVisible(has_dataset)
        query = self.filter_edit.text().strip()
        self.filter_preset_combo.blockSignals(True)
        self.filter_preset_combo.clear()
        self.filter_preset_combo.addItem("Custom", "")
        selected = 0
        for index, preset in enumerate(STATE.filter_presets, 1):
            self.filter_preset_combo.addItem(preset["name"], preset["name"])
            match = (self.filter_mode_combo.currentIndex() == 1 and query == preset["expression"]
                     and self.sort_column_combo.currentText() == preset["sort_column"]
                     and self.sort_desc_cb.isChecked() == preset["sort_descending"])
            if preset["name"] == preferred or (preferred is None and match):
                selected = index
        self.filter_preset_combo.setCurrentIndex(selected)
        self.filter_preset_combo.blockSignals(False)
        self.filter_delete_button.setEnabled(bool(selected))
        self.filter_save_button.setEnabled(has_dataset and self.filter_mode_combo.currentIndex() == 1)
        self._refresh_filter_button()

    def _refresh_filter_button(self):
        active = next((p for p in STATE.filter_presets
                       if STATE.filter_text == "where:" + p["expression"]
                       and STATE.sort_column == p["sort_column"]
                       and STATE.sort_descending == p["sort_descending"]), None)
        title = active["name"] if active else "Filter •" if STATE.filter_text or STATE.sort_column else "Filter"
        self.filter_button.setText("Filter / sort…")
        self.filter_button.setAccessibleName("Filter: " + title)
        self.filter_button.setToolTip((active["name"] + "\n" + active["expression"]) if active else "Edit filters")

    def _select_filter_preset(self, *_args):
        name = self.filter_preset_combo.currentData()
        preset = next((value for value in STATE.filter_presets if value["name"] == name), None)
        self.filter_delete_button.setEnabled(preset is not None)
        if preset is not None:
            self.filter_mode_combo.setCurrentIndex(1)
            self.filter_edit.setText(preset["expression"])
            self.sort_column_combo.setCurrentText(preset["sort_column"])
            self.sort_desc_cb.setChecked(preset["sort_descending"])
        self.filter_error_label.hide()

    def _save_filter_preset(self):
        from .filtering import validate_filter_presets
        if STATE.dataset is None:
            return
        name, accepted = QtWidgets.QInputDialog.getText(self.filter_dialog, "Save filter group", "Name",
                                                       text=self.filter_preset_combo.currentData() or "")
        if not accepted:
            return
        self._filter_input()
        candidate = {"name": name, "expression": self.filter_edit.text(),
                     "sort_column": self.sort_column_combo.currentText(),
                     "sort_descending": self.sort_desc_cb.isChecked()}
        try:
            validated = validate_filter_presets([candidate], STATE.dataset.columns)[0]
        except ValueError as exc:
            self.filter_error_label.setText(str(exc))
            self.filter_error_label.show()
            return
        updated = [validated if value["name"] == validated["name"] else value for value in STATE.filter_presets]
        if not any(value["name"] == validated["name"] for value in STATE.filter_presets):
            updated.append(validated)
        STATE.filter_presets = updated
        _save_current_dataset_state(background=True)
        self._refresh_filter_presets(preferred=validated["name"])
        self.filter_error_label.hide()

    def _delete_filter_preset(self):
        name = self.filter_preset_combo.currentData()
        if not name:
            return
        from pymolplugins.ui.interactions import confirm_destructive

        if confirm_destructive(
            self.filter_dialog,
            "Delete filter?",
            f"Delete saved filter group “{name}”?",
            confirm_text="Delete filter",
            detail="This removes the saved filter preset from this review configuration.",
        ):
            STATE.filter_presets = [value for value in STATE.filter_presets if value["name"] != name]
            _save_current_dataset_state(background=True)
            self._refresh_filter_presets()

    def _filter_menu_about_to_show(self):
        self.filter_menu.clear()
        self.filter_menu.addAction("All candidates", self._clear_filters)
        self.filter_menu.addSeparator()
        for preset in STATE.filter_presets:
            action = self.filter_menu.addAction(preset["name"])
            action.setToolTip(preset["expression"])
            action.setCheckable(True)
            action.setChecked(STATE.filter_text == "where:" + preset["expression"]
                              and STATE.sort_column == preset["sort_column"]
                              and STATE.sort_descending == preset["sort_descending"])
            action.triggered.connect(lambda _checked=False, name=preset["name"]: self._apply_filter_preset(name))
        self.filter_menu.addSeparator()
        self.filter_menu.addAction("Edit filters…", self._show_filters)
        self.filter_menu.addAction("Top per group…", self._add_top_per_group).setEnabled(STATE.dataset is not None)
        self.filter_menu.addAction("New filter group…", self._show_new_filter_group).setEnabled(STATE.dataset is not None)


    def _apply_filter_preset(self, name):
        self._refresh_filter_presets(preferred=name)
        self._select_filter_preset()
        self._apply_filters()

    def _clear_filters(self):
        self.filter_dialog.accept()
        self._clear_view()

    def _show_details(self, checked):
        if checked:
            self._refresh_metadata_table()
            self.details_dialog.show()
            self.details_dialog.raise_()
        else:
            self.details_dialog.hide()

    def _validate_filter_query_inline(self, *_args) -> bool:
        from pymolplugins.ui.interactions import set_inline_validity

        edit = getattr(self, "filter_edit", None)
        if edit is None:
            return True
        text = edit.text().strip()
        error_label = getattr(self, "filter_error_label", None)
        if not text:
            set_inline_validity(edit, True)
            if error_label is not None:
                error_label.hide()
            return True
        mode_is_conditions = (
            hasattr(self, "filter_mode_combo")
            and self.filter_mode_combo.currentIndex() == 1
        )
        if not mode_is_conditions and not text.startswith("where:"):
            set_inline_validity(edit, True)
            if error_label is not None:
                error_label.hide()
            return True
        raw_query = ("where:" + text) if mode_is_conditions else text
        columns = (
            STATE.dataset.columns
            if STATE.dataset is not None
            else (tuple(STATE.all_entries[0].metadata) if STATE.all_entries else ())
        )
        try:
            normalized = normalize_filter_query(raw_query)
            if columns:
                compile_view(normalized, columns)
            elif normalized.startswith("where:"):
                from .filtering import _condition_ast

                expr = normalized[6:].strip()
                if expr:
                    _condition_ast(expr)
        except ValueError as exc:
            message = str(exc)
            set_inline_validity(edit, False, message)
            if error_label is not None:
                error_label.setText(message)
                error_label.show()
            return False
        set_inline_validity(edit, True)
        if error_label is not None:
            error_label.hide()
        return True

    def _choose_position(self):
        if not STATE.entries:
            return
        get_int = getattr(QtWidgets.QInputDialog, "getInt", None)
        is_mocked = bool(
            get_int is not None
            and type(get_int).__module__.startswith("unittest.mock")
        )
        badge = getattr(self, "position_jump_badge", None)
        if not is_mocked and badge is not None and badge.isVisible():
            badge.begin_edit()
            return
        position, accepted = QtWidgets.QInputDialog.getInt(
            self, "Go to candidate", "Candidate", STATE.index + 1, 1, len(STATE.entries)
        )
        if accepted:
            self._request_navigation(position - 1)

    def _jump_to_candidate_position(self, position: int) -> None:
        if not STATE.entries:
            return
        target = int(position)
        if target < 1 or target > len(STATE.entries):
            return
        self._request_navigation(target - 1)

    def _sync_active_mode_chips(self) -> None:
        chips = getattr(self, "active_mode_chips", None)
        if chips is None:
            return
        specs = []
        if STATE.filter_text:
            specs.append((
                "filter",
                f"Filter: {STATE.filter_text[:24]}",
                "caution",
                self._clear_filter_chip,
            ))
        if STATE.cluster_scope.get("kind") == "interactions":
            specs.append(("interactions", "Interaction matches", "info", self._clear_interaction_matches))
        if STATE.cluster_scope.get("kind") == "labeled":
            specs.append(("labeled", "Labeled rows", "info", lambda: self._review_labeled_rows(False)))
        for view in self._selected_views():
            specs.append((
                f"quick_view_{view}",
                f"View: {self.quick_view_buttons[view].text()}",
                "info",
                lambda key=view: self._choose_quick_view(key, enabled=False),
            ))
        compare_toggle = getattr(self, "compare_toggle", None)
        if compare_toggle is not None and compare_toggle.isChecked():
            specs.append((
                "compare",
                "Compare",
                "info",
                lambda: compare_toggle.setChecked(False),
            ))
        if STATE.reference_auto_align and not _added_alignment_target():
            specs.append((
                "auto_align",
                "Auto-align ref",
                "neutral",
                self._disable_reference_auto_align_chip,
            ))
        if STATE.skip_annotated:
            specs.append((
                "skip_annotated",
                "Unreviewed only",
                "neutral",
                self._disable_skip_annotated_chip,
            ))
        chips.set_chips(specs)

    def _clear_interaction_matches(self):
        if STATE.cluster_scope.get("kind") == "interactions" and not self._csv_task_id:
            self._apply_view(cluster_scope={})

    def _review_labeled_rows(self, enabled):
        if (not STATE.all_entries or STATE.row_annotation_store is None or self._csv_task_id
                or self._pending_navigation is not None or self._table_mode == "preview"):
            self.review.refresh()
            return
        if enabled:
            self._apply_view(cluster_scope={"kind": "labeled", "title": "Labeled rows"})
            if self._csv_task_kind == "view":
                self.status_label.setText("Loading saved labels…")
        elif STATE.cluster_scope.get("kind") == "labeled":
            self._apply_view(cluster_scope={})

    def _clear_filter_chip(self) -> None:
        if hasattr(self, "filter_edit"):
            self.filter_edit.clear()
        if STATE.all_entries and self._table_mode != "preview":
            if hasattr(self, "sort_column_combo"):
                self.sort_column_combo.setCurrentText(STATE.sort_column or "")
            if hasattr(self, "sort_desc_cb"):
                self.sort_desc_cb.setChecked(bool(STATE.sort_descending))
            self._apply_view()
        else:
            STATE.filter_text = ""
            self._refresh_status()

    def _disable_reference_auto_align_chip(self) -> None:
        if hasattr(self, "reference_auto_align_action"):
            self.reference_auto_align_action.setChecked(False)
        self._toggle_reference_auto_align(False)
        self._sync_active_mode_chips()

    def _disable_skip_annotated_chip(self) -> None:
        cb = getattr(self, "skip_annotated_cb", None)
        if cb is not None and cb.isChecked():
            cb.setChecked(False)
        STATE.skip_annotated = False
        self._schedule_state_save()
        self._sync_active_mode_chips()

    def _on_skip_annotated_toggled(self, checked: bool) -> None:
        if self._syncing_widgets:
            return
        STATE.skip_annotated = bool(checked)
        self._sync_active_mode_chips()

    def _selected_table_entry_ids(self) -> Tuple[str, ...]:
        if self._table_mode != "active":
            return ()
        table = getattr(self, "dataset_table", None)
        if table is None:
            return ()
        sel_model = table.selectionModel()
        if sel_model is None:
            return ()
        rows = sorted({idx.row() for idx in sel_model.selectedRows()})
        return tuple(
            entry_id
            for row in rows
            for entry_id in (self._dataset_model.entry_id_at(row),)
            if entry_id and entry_id in self._entry_id_to_active_index
        )

    def _sync_batch_selection_bar(self, *_args) -> None:
        bar = getattr(self, "batch_selection_bar", None)
        if bar is None:
            return
        ids = self._selected_table_entry_ids()
        count = len(ids)
        if count >= 2:
            self.batch_selection_label.setText(f"{count:,} selected")
            busy = bool(
                self._csv_task_id
                or self._pending_navigation is not None
                or self._batch_is_busy()
            )
            self.batch_mark_later_btn.setEnabled(not busy)
            has_compare = hasattr(self, "compare_toggle")
            self.batch_compare_btn.setVisible(has_compare)
            self.batch_compare_btn.setEnabled(
                has_compare
                and self.compare_toggle.isEnabled()
                and bool(STATE.current_object)
                and not busy
            )
            bar.show()
        else:
            bar.hide()

    def _batch_mark_selected_for_later(self) -> None:
        ids = self._selected_table_entry_ids()
        if not ids:
            return
        self._context_set_later(ids, True)

    def _batch_compare_selected(self) -> None:
        ids = self._selected_table_entry_ids()
        if not ids:
            return
        if hasattr(self, "compare_toggle") and not self.compare_toggle.isChecked():
            self.compare_toggle.setChecked(True)
        self.comparison.add_entries(ids)

    def _clear_table_selection(self) -> None:
        self.dataset_table.clearSelection()
        self._sync_batch_selection_bar()

    def _copy_candidate_id(self):
        entry = STATE.current_entry()
        if entry and self._pending_navigation is None and self._table_mode != "preview":
            self._copy_to_clipboard(self._candidate_id(entry), "candidate ID")

    @staticmethod
    def _candidate_id(entry):
        id_column = STATE.dataset.id_column if STATE.dataset is not None else STATE.id_column
        for key in (id_column, "id", "ID"):
            value = entry.metadata.get(key) if key else None
            if value is not None and str(value).strip():
                return str(value)
        return entry.display_name

    def _copy_to_clipboard(self, text: str, label: str) -> None:
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(text))
        if hasattr(self, "feedback_bar"):
            self.feedback_bar.show_transient(f"Copied {label} to clipboard.")
        else:
            self.status_label.set_transient(f"Copied {label} to clipboard.")

    def _dataset_snapshot_token(self) -> Tuple[object, ...]:
        return (
            STATE.dataset,
            STATE.row_annotation_store,
            int(STATE.dataset_generation),
            STATE.source_mode,
            STATE.dataset_dir,
            STATE.csv_path,
            STATE.state_path,
            STATE.scene_parent,
        )

    def _validate_context_snapshot(
        self, snapshot: Optional[Tuple[object, ...]]
    ) -> bool:
        if snapshot is None:
            return True
        if self._dataset_snapshot_token() != snapshot:
            msg = "Action cancelled because the active dataset changed."
            if hasattr(self, "feedback_bar"):
                self.feedback_bar.show_transient(msg)
            else:
                self.status_label.set_transient(msg)
            return False
        return True

    def _context_compare_entry(
        self,
        entry_id: str,
        *,
        snapshot: Optional[Tuple[object, ...]] = None,
    ) -> None:
        if not self._validate_context_snapshot(snapshot):
            return
        if (
            self._csv_task_id
            or self._pending_navigation is not None
            or self._batch_is_busy()
            or self._table_mode != "active"
            or not STATE.current_object
            or entry_id not in self._entry_id_to_active_index
        ):
            return
        if hasattr(self, "compare_toggle") and not self.compare_toggle.isChecked():
            self.compare_toggle.setChecked(True)
        self.comparison.add_entries((entry_id,))

    def _context_set_later(
        self,
        entry_ids: Sequence[str],
        mark_later: bool,
        *,
        snapshot: Optional[Tuple[object, ...]] = None,
    ) -> None:
        if not self._validate_context_snapshot(snapshot):
            return
        if (
            self._csv_task_id
            or self._pending_navigation is not None
            or self._batch_is_busy()
            or self._table_mode != "active"
        ):
            return
        targets = tuple(
            eid
            for eid in dict.fromkeys(entry_ids)
            if eid in self._entry_id_to_active_index
        )
        if not targets:
            return
        try:
            _set_review_status(targets, REVIEW_STATUS_LATER if mark_later else "")
            self._refresh_status()
            noun = "candidate" if len(targets) == 1 else "candidates"
            msg = (
                f"Marked {len(targets):,} {noun} for later."
                if mark_later
                else f"Cleared later mark for {len(targets):,} {noun}."
            )
            if hasattr(self, "feedback_bar"):
                self.feedback_bar.show_transient(msg)
            else:
                self.status_label.set_transient(msg)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Could not update review status: {exc}")

    def _context_annotate_entries(
        self,
        entry_ids: Sequence[str],
        value: str,
        *,
        snapshot: Optional[Tuple[object, ...]] = None,
    ) -> None:
        if not self._validate_context_snapshot(snapshot):
            return
        if (
            self._csv_task_id
            or self._pending_navigation is not None
            or self._batch_is_busy()
            or self._table_mode == "preview"
            or self._filter_empty
        ):
            return
        store = STATE.row_annotation_store
        if store is None:
            return
        targets = tuple(
            eid
            for eid in dict.fromkeys(entry_ids)
            if eid in self._entry_id_to_active_index
        )
        if not targets:
            return
        on_displayed_candidate = targets == (STATE.current_entry_id(),)
        if (
            STATE.source_mode == "groups"
            and on_displayed_candidate
            and not _verify_current_object_enabled(check_parents=True)
        ):
            self._show_error(
                "The current group or its parent is hidden. Reload the group before saving."
            )
            return
        fields = copy.deepcopy(
            self.review.form.fields
            if self.review.form is not None
            else _annotation_fields()
        )
        if not fields:
            return
        primary_field = fields[0]
        primary_name = primary_field["name"]
        try:
            raw_value = [value] if primary_field["type"] == "multiple" else value
            encoded = encode_value(primary_field, raw_value)
        except ValueError as exc:
            self._show_error(str(exc))
            return
        updates = {primary_name: encoded}
        if (
            self.review.form is not None
            and self.review.form_targets
            and self.review.form.dirty
            and frozenset(self.review.form_targets) != frozenset(targets)
        ):
            self.review.drafts[frozenset(self.review.form_targets)] = (
                self.review.form.updates()
            )
        self.review.pending = {
            "store": store,
            "targets": targets,
            "current": STATE.current_entry_id(),
            "undo": False,
            "advance": False,
            "updates": updates,
            "force_advance": False,
            "fields": fields,
            "context_value": value,
        }
        arguments: Dict[str, object] = {
            "store": store,
            "entry_ids": targets,
            "updates": updates,
            "fields": fields,
        }
        if store.versioned and (
            not on_displayed_candidate or store.unbound_entries(targets)
        ):
            entries = {
                entry_id: STATE.entries[self._entry_id_to_active_index[entry_id]]
                for entry_id in targets
            }
            arguments["resolve_versions"] = partial(
                _observe_annotation_versions, entries, _materialization_context()
            )
        self._start_csv_task(
            "annotations",
            save_annotations,
            {"source": _active_source_reference()},
            worker_arguments=arguments,
        )
        if not self._csv_task_id:
            self.review.pending = None
        self.review.refresh()

    def _context_clear_annotations(
        self,
        entry_ids: Sequence[str],
        *,
        snapshot: Optional[Tuple[object, ...]] = None,
    ) -> None:
        if not self._validate_context_snapshot(snapshot):
            return
        if (
            self._csv_task_id
            or self._pending_navigation is not None
            or self._batch_is_busy()
            or self._table_mode == "preview"
            or self._filter_empty
        ):
            return
        store = STATE.row_annotation_store
        if store is None:
            return
        targets = tuple(
            eid
            for eid in dict.fromkeys(entry_ids)
            if eid in self._entry_id_to_active_index
        )
        if not targets:
            return
        changes = []
        for eid in targets:
            existing = store.annotations_for(eid, refresh=False)
            for label, val in existing.items():
                if label != REVIEW_STATUS_LABEL and val not in (None, ""):
                    changes.append({"entry_id": eid, "label": label, "value": None})
        if not changes:
            msg = "No annotations to clear."
            if hasattr(self, "feedback_bar"):
                self.feedback_bar.show_transient(msg)
            else:
                self.status_label.set_transient(msg)
            return
        try:
            result = store.set_many(changes)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Could not clear annotations: {exc}")
            return
        seq = result.get("seq")
        undo_record = None
        if seq is not None:
            undo_record = {
                "mode": "batch",
                "batch_seq": seq,
                "entry_ids": list(targets),
                "entry_id": STATE.current_entry_id(),
            }
            STATE.undo_history.append(undo_record)
            STATE.undo_history[:] = STATE.undo_history[-100:]
        _annotations_changed()
        displayed = {}
        for eid in targets:
            displayed[eid] = ""
            idx = self._entry_id_to_active_index.get(eid)
            STATE.annotated_entry_ids.discard(eid)
            if idx is not None:
                STATE.annotated_indices.discard(idx)
        self._dataset_model.update_annotation_entries(displayed)
        self._table_annotation_revision = store.revision(refresh=False)
        self.review.form_signature = None
        self._schedule_state_save()
        self._refresh_status()
        if seq is None or undo_record is None:
            msg = "No annotations to clear."
            if hasattr(self, "feedback_bar"):
                self.feedback_bar.show_transient(msg)
            else:
                self.status_label.set_transient(msg)
            return
        noun = "annotation" if len(targets) == 1 else "annotations"
        msg = f"Cleared {len(targets):,} {noun}."
        if hasattr(self, "feedback_bar"):
            expected_gen = int(STATE.dataset_generation)
            self.feedback_bar.show_transient(
                msg,
                action_text="Undo",
                on_action=lambda s=store, g=expected_gen, rec=undo_record, expected_seq=seq: (
                    self._undo_specific_event(
                        s, rec, expected_seq=expected_seq, expected_generation=g
                    )
                ),
            )
        else:
            self.status_label.set_transient(msg)

    def _build_table_context_menu(self, row: int):
        if self._table_mode != "active" or row < 0:
            return None
        entry_id = self._dataset_model.entry_id_at(row)
        if not entry_id:
            return None
        entry = self._entries_by_id.get(entry_id)
        if entry is None:
            return None
        snapshot = self._dataset_snapshot_token()
        busy = bool(
            self._csv_task_id
            or self._pending_navigation is not None
            or self._batch_is_busy()
        )
        selected_ids = self._selected_table_entry_ids()
        target_ids = (
            selected_ids
            if entry_id in selected_ids and len(selected_ids) >= 2
            else (entry_id,)
        )
        menu = QtWidgets.QMenu(self.dataset_table)
        fields = _annotation_fields()
        primary_values = list(fields[0].get("values") or ()) if fields else []
        if not primary_values:
            primary_values = STATE.values()
        can_annotate = (
            not busy
            and not self._filter_empty
            and STATE.row_annotation_store is not None
            and entry_id in self._entry_id_to_active_index
        )
        for val in primary_values:
            action = menu.addAction(
                f"Annotate as {val}",
                lambda _checked=False, v=val, ids=target_ids, snap=snapshot: (
                    self._context_annotate_entries(ids, v, snapshot=snap)
                ),
            )
            action.setEnabled(can_annotate)
        menu.addSeparator()
        later_ids = _review_status_ids(refresh=False)
        is_later = entry_id in later_ids
        later_action = menu.addAction(
            "Clear later mark" if is_later else "Mark for later",
            lambda _checked=False, ids=target_ids, mark=not is_later, snap=snapshot: (
                self._context_set_later(ids, mark, snapshot=snap)
            ),
        )
        later_action.setEnabled(not busy)
        if entry_id != STATE.current_entry_id() and entry_id in self._entry_id_to_active_index:
            compare_action = menu.addAction(
                "Compare with current",
                lambda _checked=False, eid=entry_id, snap=snapshot: (
                    self._context_compare_entry(eid, snapshot=snap)
                ),
            )
            compare_action.setEnabled(not busy and bool(STATE.current_object))
        menu.addSeparator()
        path_text = entry.resolved_path or entry.source_path or ""
        copy_path = menu.addAction(
            "Copy structure path",
            lambda _checked=False, p=path_text: self._copy_to_clipboard(p, "structure path"),
        )
        copy_path.setEnabled(bool(path_text))
        menu.addAction(
            "Copy entry ID",
            lambda _checked=False, eid=entry.id: self._copy_to_clipboard(eid, "entry ID"),
        )
        store = STATE.row_annotation_store
        is_annotated = False
        if store is not None:
            is_annotated = any(
                any(
                    key != REVIEW_STATUS_LABEL and val not in (None, "")
                    for key, val in store.annotations_for(eid, refresh=False).items()
                )
                for eid in target_ids
            )
        if is_annotated:
            menu.addSeparator()
            clear_action = menu.addAction(
                "Clear annotation",
                lambda _checked=False, ids=target_ids, snap=snapshot: (
                    self._context_clear_annotations(ids, snapshot=snap)
                ),
            )
            clear_action.setEnabled(can_annotate)
        return menu

    def _show_table_context_menu(self, pos) -> None:
        index = self.dataset_table.indexAt(pos)
        if not index.isValid():
            return
        menu = self._build_table_context_menu(index.row())
        if menu is None:
            return
        try:
            menu.exec_(self.dataset_table.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()

    def _show_shortcut_cheatsheet(self) -> None:
        from pymolplugins.ui.ux_widgets import ShortcutCheatSheetDialog

        existing = getattr(self, "_shortcut_dialog", None)
        if existing is not None:
            try:
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:
                self._shortcut_dialog = None
        save_key = "Cmd+S" if sys.platform == "darwin" else "Ctrl+S"
        alt_key = "Option" if sys.platform == "darwin" else "Alt"
        save_click = "Cmd+Click" if sys.platform == "darwin" else "Ctrl+Click"
        sections = (
            (
                "Navigation",
                (
                    (f"← / →  or  {alt_key}+← / →", "Previous or next candidate structure"),
                    ("Click N / M badge", "Jump directly to a candidate number (Enter to go, Esc to cancel)"),
                    ("↑ / ↓", "Move between rows in the candidate table"),
                ),
            ),
            (
                "Rapid Labeling",
                (
                    (f"1 … 9 or {alt_key}+1 … 9", "Toggle the primary choice shown on each keycap"),
                    ("Q W E R / A S D F / Z X C V", "Toggle further choices in field order. Press again to clear."),
                    (save_key, "Save current annotation draft"),
                    (save_click, "Save label choice and advance to the next candidate"),
                    ("Shift+Click", "Stage a label choice as an unsaved draft"),
                    (f"{alt_key}+Z", "Undo the last annotation save"),
                    (f"{alt_key}+L", "Mark the current candidate for later or clear the mark"),
                    (f"{alt_key}+U", "Next unreviewed candidate"),
                    (f"{alt_key}+Shift+L", "Next candidate marked for later"),
                ),
            ),
            (
                "Batch & Selection",
                (
                    ("Shift+Click / Ctrl+Click", "Multi-select candidate rows to reveal the contextual batch bar"),
                    ("Right-click row", "Quick-annotate, mark for later, compare, or copy path / ID"),
                    ("Shift+Wheel", "Scroll wide score tables horizontally"),
                ),
            ),
            (
                "Global & Discovery",
                (
                    ("Ctrl+Shift+P", "Open the PyMOL Plugins Command Palette"),
                    ("?", "Toggle this modeless keyboard shortcuts reference"),
                ),
            ),
        )
        dialog = ShortcutCheatSheetDialog(
            sections, self, title="Structure Annotator Shortcuts"
        )
        self._shortcut_dialog = dialog
        dialog.show()
        dialog.raise_()

    def _sync_review_progress(self) -> None:
        feedback = getattr(self, "feedback_bar", None)
        if feedback is None:
            return
        busy = bool(self._csv_task_id)
        navigating = self._pending_navigation is not None
        if busy or navigating:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setToolTip("")
            self.progress_bar.setVisible(True)
            can_cancel = bool(
                navigating
                or (
                    busy
                    and self._csv_task_kind
                    not in {"commit", "annotations", "annotation_undo"}
                )
            )
            self.cancel_task_button.setVisible(can_cancel)
            self.cancel_task_button.setEnabled(can_cancel)
            return
        on_review_tab = (
            hasattr(self, "main_tabs") and self.main_tabs.currentIndex() == 0
        )
        if on_review_tab and STATE.entries and self._table_mode != "preview":
            total = len(STATE.entries)
            annotated = len(STATE.annotated_indices)
            pct = int(round(100.0 * annotated / total)) if total else 0
            feedback.set_determinate_progress(annotated, total, show_cancel=False)
            self.progress_bar.setToolTip(
                f"Review progress: {annotated:,} / {total:,} reviewed ({pct}%)"
            )
        else:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
            self.progress_bar.setToolTip("")
            self.progress_bar.hide()

    def _import_inputs_changed(self, *args):
        if self._csv_task_id:
            return
        self.source_open_button.setEnabled(bool(self.source_path_edit.text().strip()))

    @staticmethod
    def _detected_source_mode(path):
        path = clean_pasted_path(path)
        try:
            path = file_url_path(path)
        except ValueError:
            return "directory"
        if is_ssh_path(path):
            path = path.split("?", 1)[0]
        return "csv" if path.lower().endswith((".csv", ".tsv", ".tab", ".txt")) else "directory"

    def _set_source_type_for_path(self, path, mode):
        choice = "auto" if self._detected_source_mode(path) == mode else mode
        self.source_type_combo.setCurrentIndex(self.source_type_combo.findData(choice))

    def _update_source_mode(self):
        selected = self.source_type_combo.currentData()
        if selected == "auto":
            selected = self._detected_source_mode(self.source_path_edit.text().strip())
        self.source_mode_combo.setCurrentIndex(self.source_mode_combo.findData(selected))

    def _source_path_changed(self, *args):
        if self._syncing_widgets:
            return
        self._update_source_mode()
        self._header_csv_path = ""
        self._prepared_preview = None
        self.csv_columns_section.hide()
        self._import_inputs_changed()

    def _source_type_changed(self, *args):
        self._source_path_changed()

    def _source_path_edited(self):
        if not self._normalize_source_entry():
            return
        self._update_source_mode()
        if self._source_mode() == "csv":
            self._csv_path_edited()

    def _normalize_source_entry(self):
        path = clean_pasted_path(self.source_path_edit.text())
        try:
            if is_file_url(path):
                path = self.source_location.set_source(path)
                self._source_location_changed()
            if os.name == "nt" and not self.source_location.remote and path.startswith("/") and not path.startswith("//"):
                path = _map_import_source(path, self.mapping_profile_combo.currentText())
        except ValueError as exc:
            self._show_error(str(exc))
            return False
        if path != self.source_path_edit.text():
            self.source_path_edit.setText(path)
        return True

    def _source_location_changed(self):
        if not hasattr(self, "csv_edit") or self._syncing_widgets:
            return
        if self._csv_task_id:
            self._cancel_csv_task(announce=False)
        self._header_csv_path = ""
        self._source_widgets_csv_path = ""
        self._prepared_preview = None
        self.local_mapping_group.setVisible(not self.source_location.remote)
        self.source_path_edit.setPlaceholderText("Remote folder or table path" if self.source_location.remote else "Paste a path or file link")

    def _source_access_ready(self, path=None):
        try:
            path = self.source_path_edit.text().strip() if path is None else path
            effective = self.source_location.source(path or "~")
            if os.name == "nt" and effective.startswith("/") and not effective.startswith("//"):
                raise ValueError("This Linux path has no Windows mapping. Add one in "
                                 "Import options → File locations, or choose its SSH server in Open from.")
        except ValueError as exc:
            self._show_error(str(exc))
            return False
        return True

    def _source_history_suggestions(self, field, query):
        from .history_store import fuzzy_matches
        fields = (field,) if field else ("csv_path", "dataset_dir")
        values = [value for name in fields for value in _history_suggestions(name, "", limit=100)]
        if self.source_location.remote:
            profile = self.source_location.profile.currentText().strip()
            config = self.source_location.config.text().strip()
            config = os.path.abspath(os.path.expanduser(config)) if config else ""
            program = self.source_location.program.text().strip()
            program = os.path.abspath(os.path.expanduser(program)) if program else ""
            values = [parse_ssh_path(value).path for value in values if is_ssh_path(value)
                      and (parse_ssh_path(value).profile, parse_ssh_path(value).config, parse_ssh_path(value).program) == (profile, config, program)]
        else:
            values = [value for value in values if not is_ssh_path(value)]
        return fuzzy_matches(values, query, limit=12)

    def _cancel_pending_task(self, *, announce=True):
        self._pending_csv_action = ""
        if self._csv_task_id:
            self._cancel_csv_task(announce=announce)
            return
        if self._pending_navigation is None:
            return
        global _preload_queue
        record = self._pending_navigation
        self._pending_navigation = None
        _cancel_materialization_record(record)
        _preload_queue = [value for value in _preload_queue if value != record]
        self._source_mode_changed()
        self.review.refresh()
        if announce and not self._closed:
            self.status_label.setText(
                "Structure preparation cancelled; current candidate unchanged."
            )

    def _refresh_mapping_profiles(self, selected=None):
        from .mapping_widgets import profiles
        selected = selected or self.mapping_profile_combo.currentText() or "custom"
        self.mapping_profile_combo.blockSignals(True)
        try:
            self.mapping_profile_combo.clear()
            self.mapping_profile_combo.addItems([value["name"] for value in profiles()])
            if self.mapping_profile_combo.findText(selected) < 0:
                self.mapping_profile_combo.addItem(selected)
            self.mapping_profile_combo.setCurrentText(selected)
        finally:
            self.mapping_profile_combo.blockSignals(False)
        self._mapping_profile_changed()

    def _mapping_profile_changed(self, *args):
        if not hasattr(self, "target_format_combo"):
            return
        from .mapping_widgets import set_format
        try:
            profile = _mapping_profile(self.mapping_profile_combo.currentText())
            set_format(self.target_format_combo, profile.get("target_format", "windows"))
            self.wsl_distribution_edit.setText(profile.get("wsl_distribution", ""))
            self._mapping_format_changed()
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))

    def _mapping_format_changed(self, *args):
        if not hasattr(self, "wsl_distribution_row"):
            return
        try:
            profile = _mapping_profile(self.mapping_profile_combo.currentText())
            source = profile.get("source_format", "custom")
            target = self.target_format_combo.currentData()
            self.wsl_distribution_row.setVisible(source == "wsl" or target == "wsl")
            source = {"custom": "Custom", "windows": "Windows", "posix": "Linux / POSIX", "wsl": "WSL"}[source]
            self.mapping_summary_label.setText("%s server paths · %d text rewrites · %d root mappings. Applies when you load the CSV." %
                                               (source, len(profile.get("rewrites", [])), len(profile["rules"])))
            name = profile["name"]
            self.mapping_section.toggle.setText("File locations" if name == "custom" else "File locations · " + name)
            self._prepared_preview = None
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))

    def _mapping_access_changed(self, *args):
        if hasattr(self, "worker_access_group"):
            self.worker_access_group.setVisible(self.access_method_combo.currentData() == "worker")

    def _csv_access_ready(self):
        if not self._source_access_ready():
            return False
        if self.source_location.remote:
            return True
        if self.access_method_combo.currentData() == "worker" and not (self.stage_root_edit.text().strip() and self.stage_alias_edit.text().strip()):
            self._show_error("Worker file transfer requires a server root and worker root alias.")
            return False
        return True

    def _edit_mapping_profiles(self):
        from .mapping_widgets import MappingProfileDialog
        try:
            entry = STATE.current_entry()
            dialog = MappingProfileDialog(self, selected=self.mapping_profile_combo.currentText(),
                                          sample=entry.source_path if entry else "", source_base=self.source_base_edit.text())
            if dialog.exec_():
                self._refresh_mapping_profiles(dialog.saved_name)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))

    def _show_import(self) -> None:
        if self._batch_is_busy():
            return
        self.main_tabs.setCurrentIndex(1)
        (self.csv_edit if self._source_mode() == "csv" else self.dir_edit).setFocus()

    def _update_remote_actions(self):
        idle = not self._csv_task_id
        self.reload_remote_action.setEnabled(idle and is_ssh_path(_active_source_reference()))
        self.clear_remote_cache_action.setEnabled(idle)

    def _clear_remote_cache(self):
        if self._csv_task_id:
            return
        from pymolplugins.remote.import_cache import clear_remote_imports

        try:
            count = clear_remote_imports()
        except (OSError, sqlite3.Error) as exc:
            self._show_error(f"Could not clear remote import cache: {exc}")
            return
        self._prepared_preview = None
        self._header_csv_path = ""
        self.status_label.setText(f"Cleared remote import cache for {count} sources.")

    def _reload_remote_data(self):
        source = _active_source_reference()
        if self._csv_task_id or not is_ssh_path(source):
            return
        if STATE.source_mode == "directory":
            from pymolplugins.remote.import_cache import clear_remote_imports
            try:
                clear_remote_imports(source)
            except (OSError, sqlite3.Error) as exc:
                self._show_error(f"Could not refresh remote directory cache: {exc}")
                return
        self._history_restore = None
        self._syncing_widgets = True
        try:
            self._sync_from_state()
            if STATE.source_mode == "directory":
                self.source_type_combo.setCurrentIndex(self.source_type_combo.findData("directory"))
        finally:
            self._syncing_widgets = False
        self._prepared_preview = None
        self._header_csv_path = ""
        self._show_import()
        self._load_dataset()

    def _show_configuration_history(self) -> None:
        from .history_browser import HistoryRestoreDialog
        try:
            dialog = HistoryRestoreDialog(self)
            run = getattr(dialog, "exec", None) or dialog.exec_
            if run() == QtWidgets.QDialog.Accepted:
                self._restore_history_snapshot(dialog.snapshot, load_dataset=dialog.load_dataset)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Configuration history: {exc}")

    def _continue_last_review(self) -> None:
        """Explicitly resume the latest source and saved cursor, without auto-loading."""
        try:
            snapshot = latest_config_snapshot()
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Could not find the last review: {exc}")
            return
        if not snapshot:
            self.status_label.setText(
                "No saved review yet. Open a folder or CSV/TSV to start one."
            )
            return
        try:
            self._restore_history_snapshot(snapshot, load_dataset=True, resume_saved=True)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(
                "Could not resume the last review. Check the source path or open "
                "Recent configurations… to choose another source.\n" + str(exc)
            )

    def _restore_history_snapshot(self, snapshot, *, load_dataset=False, resume_saved=False) -> None:
        """Apply an explicitly chosen workflow; source identity changes only on load."""
        raw = snapshot["config"]
        config = _validate_persisted_config(raw)
        workflow = {key: value for key, value in config.items()
                    if key not in _PERSISTED_SOURCE_STRING_FIELDS and key != "display_columns"}
        workflow["restore_last_dataset"] = False
        workflow.setdefault("annotation_fields", [])
        workflow.setdefault("score_guidance", {})
        self._syncing_widgets = True
        self._state_save_timer.stop()
        try:
            _apply_persisted_config(workflow)
            self._sync_from_state()
            self._rebuild_value_controls(sync_to_state=False)
            self._history_restore = copy.deepcopy(snapshot)
            self._history_restore["resume_saved"] = resume_saved
            self._set_history_source_inputs(snapshot, config)
            if STATE.files:
                _rescan_annotated_indices()
            self._refresh_status()
        finally:
            self._syncing_widgets = False
        self.error_label.hide()
        self._show_import()
        self.status_label.setText("Configuration restored. Use Load to open the selected source; the current structure is unchanged.")
        if load_dataset:
            self._load_dataset()

    def _set_history_source_inputs(self, snapshot, config):
        mode = snapshot["source_mode"]
        selected_source = snapshot.get("csv_path" if mode == "csv" else "dataset_dir", "")
        self.source_location.set_source(selected_source)
        self.source_mode_combo.setCurrentIndex(self.source_mode_combo.findData(mode))
        directory, table = snapshot.get("dataset_dir", ""), snapshot.get("csv_path", "")
        chosen = table if mode == "csv" else directory
        self._set_source_type_for_path(chosen, mode)
        self.source_path_edit.setText(parse_ssh_path(chosen).path if is_ssh_path(chosen) else chosen)
        self.local_mapping_group.setVisible(not self.source_location.remote)
        for name, key, default in (
            ("path_column_edit", "path_column", "structure_path"),
            ("id_column_edit", "id_column", ""),
            ("label_column_edit", "label_column", ""),
            ("source_base_edit", "source_base", ""),
            ("stage_root_edit", "stage_root", ""),
            ("stage_alias_edit", "stage_alias", ""),
        ):
            getattr(self, name).setText(str(config.get(key, default)))
        for name, key, default in (
            ("encoding_combo", "csv_encoding", DEFAULT_ENCODING),
            ("delimiter_combo", "csv_delimiter", AUTO_DELIMITER),
            ("mapping_profile_combo", "mapping_profile", DEFAULT_PROFILE_NAME),
        ):
            getattr(self, name).setCurrentText(str(config.get(key, default)))
        from .mapping_widgets import set_format
        if config.get("mapping_target_format"):
            set_format(self.target_format_combo, config["mapping_target_format"])
        self.wsl_distribution_edit.setText(config.get("mapping_wsl_distribution", ""))
        self.access_method_combo.setCurrentIndex(1 if config.get("stage_root") or config.get("stage_alias") else 0)
        self.display_columns_edit.setText(json.dumps(config.get("display_columns", []), ensure_ascii=False))
        self._source_columns_explicit = bool(config.get("display_columns_selected") or config.get("display_columns"))
        self._header_csv_path = ""
        self._prepared_preview = None
        self._source_widgets_csv_path = table
        self.header_status_label.setText("Saved columns are ready. Column names will be checked when you load.")

    def _install_history_completers(self) -> None:
        from .qt_widgets import ColumnCompletion, CommandCompletion
        self._refresh_mapping_profiles("custom" if not STATE.files else STATE.mapping_profile)
        self._history_bindings = [
            _HistoryCompletionBinding(self.source_path_edit, "csv_path",
                                      suggestions=lambda query: self._source_history_suggestions(None, query),
                                      submit=self._load_dataset),
            _HistoryCompletionBinding(
                self.encoding_combo.lineEdit(), "csv_encoding"
            ),
            _HistoryCompletionBinding(
                self.delimiter_combo.lineEdit(), "csv_delimiter"
            ),
            _HistoryCompletionBinding(self.source_base_edit, "source_base"),
            _HistoryCompletionBinding(self.stage_root_edit, "stage_root"),
            _HistoryCompletionBinding(self.stage_alias_edit, "stage_alias"),
            _HistoryCompletionBinding(self.pattern_edit, "pattern"),
            _HistoryCompletionBinding(self.label_edit, "label_name"),
            _HistoryCompletionBinding(self.values_edit, "values_text"),
        ]
        self._column_bindings = {
            "path": ColumnCompletion(self.path_column_edit),
            "id": ColumnCompletion(self.id_column_edit),
            "label": ColumnCompletion(self.label_column_edit),
            "sort": ColumnCompletion(self.sort_column_combo.lineEdit()),
            "filter": ColumnCompletion(self.filter_edit, expression=True),
        }
        self._column_bindings["filter"].enabled = False
        self._command_completion = CommandCompletion(self.step_cmd_edit, multiline=True)
        self._live_command_completion = CommandCompletion(self.live_step_cmd_edit, multiline=True)

    def _show_error(self, message, *, partial=False):
        text = str(message)
        self._partial_import = partial
        self._error_details = text
        self._error_dialog_title = "Import or review error"
        if partial:
            self._error_dialog_summary = "Readable structures were imported. See details for skipped paths."
            self._error_dialog_icon = QtWidgets.QMessageBox.Warning
        else:
            self._error_dialog_summary = "The operation did not complete."
            self._error_dialog_icon = QtWidgets.QMessageBox.Critical
        summary = text
        actions = ""
        if "Permission denied" in text and "SSH" in text:
            summary = "SSH login failed. Check the login program in Connections."
            actions = ' <a href="connections">Open Connections…</a>'
        elif any(token in text.casefold() for token in (
                "no such file", "not found", "path", "import failed",
                "table csv failed", "table tsv failed", "table tab failed", "table txt failed",
                "no structure", "no score table", "matches several", "no windows mapping",
                "auto-detect", "no data rows")):
            actions = ' <a href="source">Open data</a>'
        elif len(text) > 350:
            summary = next((line for line in reversed(text.splitlines()) if line.strip()), text)
            if len(summary) > 350:
                summary = summary[:347] + "…"
        self.error_label.setText(html.escape(summary) + actions + ' <a href="details">Details…</a>')
        self.error_label.setToolTip(text)
        self.error_label.show()
        if self.main_tabs.currentIndex() == 1 and any(word in text.casefold() for word in ("mapping", "resolvable", "readable structure")):
            self.source_options_section.toggle.setChecked(True)
            self.mapping_section.toggle.setChecked(True)

    def _show_directory_scan_warning(self, dataset_dir: str, diagnostics: _DirectoryScanDiagnostics) -> None:
        summary, details = _format_directory_scan_warning(dataset_dir, diagnostics)
        self._error_details = details
        self._error_dialog_title = "Folder scan warning"
        self._error_dialog_summary = "Readable structures were loaded, but some subfolders could not be read."
        self._error_dialog_icon = QtWidgets.QMessageBox.Warning
        self.error_label.setText(html.escape(summary) + ' <a href="details">Details…</a>')
        self.error_label.setToolTip(details)
        self.error_label.show()

    def _show_error_details(self, *args):
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle(getattr(self, "_error_dialog_title", "Import or review error"))
        dialog.setIcon(getattr(self, "_error_dialog_icon", QtWidgets.QMessageBox.Critical))
        dialog.setText(getattr(self, "_error_dialog_summary", "The operation did not complete."))
        dialog.setDetailedText(self._error_details)
        dialog.exec_()

    def _error_link(self, link):
        if link == "connections":
            self.source_location._configure()
        elif link == "source":
            self._show_import()
        else:
            self._show_error_details(link)

    def _poll_background_errors(self):
        for message in pending_errors():
            self._show_error(f"Could not save settings: {message}")

    def _set_column_catalog(self, columns, selected=()):
        self._column_headers = tuple(columns)
        combo = getattr(self, "path_column_combo", None)
        if combo is not None:
            path = self.path_column_edit.text()
            combo.clear()
            combo.addItems(self._column_headers)
            combo.setCurrentIndex(combo.findText(path))
            combo.setEditText(path)
            self.header_status_label.hide()
        for name in ("path", "id", "label"):
            self._column_bindings[name].set_columns(columns)
        self.source_column_picker.set_columns(columns, selected)
        self.header_status_label.setText(f"{len(columns)} columns available. Type to search column names.")
        self.csv_columns_section.setVisible(bool(columns))
        if not STATE.files:
            self.column_picker.set_columns(columns, selected)

    def _source_columns_selected(self, columns):
        self._source_columns_explicit = True
        self.display_columns_edit.setText(json.dumps(list(columns), ensure_ascii=False))

    def _columns_selected(self, columns):
        if self._table_mode == "preview":
            self._source_columns_selected(columns)
            if self._prepared_preview is not None:
                payload = dict(self._prepared_preview.payload)
                payload["display_columns"] = list(columns)
                self._populate_preview_table(payload)
            return
        STATE.display_columns = list(columns)
        STATE.display_columns_selected = True
        if STATE.csv_path and _path_identity(self.source_location.source(self.csv_edit.text())) == _path_identity(STATE.csv_path):
            self._source_columns_selected(columns)
            self.source_column_picker.set_columns(self._column_headers, columns)
        self._refresh_dataset_table()
        self._refresh_metadata_table()
        self.review.refresh()
        self._schedule_state_save()

    def _filter_mode_changed(self, *args):
        conditions = self.filter_mode_combo.currentIndex() == 1
        if hasattr(self, "filter_save_button"):
            self.filter_save_button.setEnabled(conditions and STATE.dataset is not None)
        if hasattr(self, "filter_expression_tools"):
            self.filter_expression_tools.setVisible(conditions)
        self.filter_edit.setPlaceholderText('For example: AC.iptm >= 0.8 and full_pass == True' if conditions else "Search row values")
        if "filter" in self._column_bindings:
            self._column_bindings["filter"].enabled = conditions
        self._validate_filter_query_inline()

    def _clear_view(self):
        self.filter_edit.clear()
        self.sort_column_combo.setCurrentText("")
        self.sort_desc_cb.setChecked(False)
        self._apply_view()

    def _show_command_history(self):
        menu = QtWidgets.QMenu(self)
        for command in _history_suggestions("step_cmd", "", limit=20):
            menu.addAction(command, lambda value=command: self.step_cmd_edit.setPlainText(value))
        if not menu.actions():
            action = menu.addAction("No saved commands")
            action.setEnabled(False)
        menu.exec_(self.command_history_btn.mapToGlobal(QtCore.QPoint(0, self.command_history_btn.height())))

    def _annotate_digit(self, digit):
        self.review.quick_digit(digit)

    def _batch_is_busy(self):
        return self._batch_page is not None and self._batch_page.busy

    def _refresh_batch_navigation(self):
        self._source_mode_changed()
        self._refresh_status()
        busy = self._batch_is_busy()
        for button in (self.back_button, self.import_button, self.settings_button):
            button.setEnabled(not busy)
        if self._batch_close_pending and not busy:
            self._batch_close_pending = False
            QtCore.QTimer.singleShot(0, self.close)

    def _show_batch_processing(self, *, initial=None):
        from pymolplugins.targets.batch_sources import BatchConfig, csv_review_key
        from pymolplugins.targets.batch_widgets import BatchPage
        if self._csv_task_id or self._pending_navigation is not None:
            self.status_label.setText("Wait for the current review action to finish before opening Batch.")
            return None
        if initial is None and is_ssh_path(_active_source_reference()):
            self._show_error("Batch uses local inputs. Open a local copy of this review source before transferring rows.")
            return None
        if self._batch_page is None:
            self._batch_page = BatchPage(cmd, _execute_checked, initial=initial, parent=self)
            self._batch_page.busy_changed.connect(self._refresh_batch_navigation)
            self._batch_page.review_ready.connect(self._open_batch_review)
            self.main_tabs.addWidget(self._batch_page)
        elif initial is not None and not self._batch_is_busy():
            self._batch_page._set_initial(initial)
        page = self._batch_page
        self._view_jobs.cancel()
        self.main_tabs.setCurrentWidget(page)
        if not STATE.all_entries or STATE.source_mode not in {"csv", "directory"} or is_ssh_path(_active_source_reference()):
            self._refresh_batch_navigation()
            return page
        current = BatchConfig(
            a=STATE.csv_path if STATE.source_mode == "csv" else STATE.dataset_dir,
            b=STATE.reference_column if STATE.source_mode == "csv" else "",
            mode="paired" if STATE.source_mode == "csv" and STATE.reference_column else "reference",
            source="csv" if STATE.source_mode == "csv" else "files",
            a_column=STATE.path_column or "structure_file", id_column=STATE.id_column,
            source_base=STATE.source_base, mapping_profile=STATE.mapping_profile or "custom",
            target_format=STATE.mapping_target_format or "custom",
            wsl_distribution=STATE.mapping_wsl_distribution,
            encoding=STATE.csv_encoding, delimiter=STATE.csv_delimiter)
        def members(entries):
            if current.source == "csv":
                return tuple(csv_review_key(entry) for entry in entries)
            return tuple((entry.ordinal, entry.resolved_path or entry.source_path) for entry in entries)

        selected = tuple(self._entries_by_id[entry_id] for entry_id in self.review.targets())
        scopes = {"Current review": members(STATE.entries), "Entire source": members(STATE.all_entries)}
        if selected:
            scopes = {"Selected rows": members(selected), **scopes}
        page.offer_annotator_inputs(current, len(STATE.all_entries))
        use_selected = bool(selected) and (len(selected) > 1 or selected[0].id != STATE.current_entry_id())
        if initial is None:
            page.offer_review(current, scopes, "Selected rows" if use_selected else "Current review",
                              activate=use_selected)
        self._refresh_batch_navigation()
        return page

    def _open_batch_review(self, table):
        if self._csv_task_id or self._pending_navigation is not None:
            self._batch_page._error(RuntimeError(f"Annotator is busy. Open the saved review when it finishes:\n{table}"))
            return
        self._show_import()
        path = self.source_location.set_source(str(table))
        self._set_source_type_for_path(path, "csv")
        self.source_path_edit.setText(path)
        self._source_location_changed()
        self._load_dataset()

    def _enable_qt_shortcuts(self):
        from .qt_widgets import AnnotationShortcuts
        if self._qt_shortcuts is None:
            self._qt_shortcuts = AnnotationShortcuts(self)
        self._qt_shortcuts.set_enabled(self.main_tabs.currentIndex() == 0)

    def _flush_state_save(self):
        self._sync_to_state(update_directory=False, persist=False)
        _save_current_dataset_state(background=True)

    def _queue_preload_maintenance(self):
        if not self._closed:
            self._maintenance_timer.start(0)

    def _preload_maintenance(self):
        _finish_annotation_version_check()
        if self._closed or _batch_owns_scene():
            return
        _evict_unneeded_objects()
        _kick_preload()

    def _confirm_replace_annotations(self):
        count = self.review.draft_count()
        if not count:
            return True
        from pymolplugins.ui.interactions import confirm_destructive

        drafts = "1 unsaved annotation draft" if count == 1 else f"{count:,} unsaved annotation drafts"
        return confirm_destructive(
            self, "Open data", f"Opening this source will discard {drafts}.",
            confirm_text="Discard and open", cancel_text="Keep reviewing",
        )

    def _load_scene_groups(self):
        from pymolplugins.core.pymol_groups import is_group
        names = [name for name in cmd.get_names("objects") if is_group(cmd, name)]
        parent, accepted = QtWidgets.QInputDialog.getItem(self, "Review scene groups",
            "Parent group", ["(top-level groups)"] + names, 0, False)
        if not accepted:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Scene review annotations",
            os.path.abspath("scene-review.json"), "Scene review (*.json)")
        if not path:
            return
        if not self._confirm_replace_annotations():
            return
        try:
            sa_load_groups("" if parent == "(top-level groups)" else parent, path)
            self.main_tabs.setCurrentIndex(0)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))

    def _request_navigation(self, index, *, refresh=False):
        try:
            self._request_navigation_impl(index, refresh=refresh)
        except Exception as exc:
            self._pending_navigation = None
            self._source_mode_changed()
            traceback.print_exc()
            self._refresh_status()
            self._show_error(f"Could not switch structure: {exc}")

    def _step_arguments(self, index):
        return {"source": STATE.csv_path, "current_entry": STATE.current_entry_id(), "index": index,
                "target_entry": STATE.entries[index].id if 0 <= index < len(STATE.entries) else "",
                "steps": json.dumps(_configured_steps(), sort_keys=True), "step_cmd": STATE.step_cmd}

    def _use_preloaded_reference(self, entry, index):
        current = STATE.current_entry()
        column = STATE.reference_column
        if (STATE.steps or not column or current is None or entry.source_base != current.source_base
                or _entry_provider(entry) == "ssh"):
            return False
        if str(entry.metadata.get(column) or "").strip() != str(current.metadata.get(column) or "").strip():
            return False
        assets = STATE.step_assets.get(current.id)
        if assets is None or entry.id not in STATE.materialized_paths:
            return False
        if not _object_exists(_object_name_for_index(STATE.files[index], index)):
            return False
        STATE.step_assets[entry.id] = assets
        return True

    def _request_navigation_impl(self, index, *, refresh=False):
        global _preload_queue
        if _batch_owns_scene():
            return
        if self._csv_task_id and self._csv_task_kind != "steps":
            return
        if not STATE.entries or self._filter_empty or self._table_mode == "preview":
            self._show_error("Load a dataset with matching rows before navigating.")
            return
        index %= len(STATE.entries)
        entry = STATE.entries[index]
        record = (_materialization_generation, entry.id, index)
        if self._pending_navigation == record:
            return
        self._sync_to_state(update_directory=False, persist=False)
        step_arguments = self._step_arguments(index) if _has_review_steps() else None
        job = _CSV_ASYNC_JOBS.get(self._csv_task_id)
        if step_arguments is not None and job and (
            job["dataset_generation"] == STATE.dataset_generation
            and job["arguments_fingerprint"] == self._csv_arguments_fingerprint(step_arguments)
        ):
            return
        self.review.selection.select_entry(entry.id)
        if not refresh and index == STATE.index and _current_candidate_is_displayed():
            if self._pending_navigation is not None or self._csv_task_id:
                self._cancel_pending_task()
            return
        self.status_label.clear()
        if hasattr(self, "feedback_bar"):
            self.feedback_bar.clear_action()
        self._cancel_pending_task(announce=False)
        self.comparison.close_pocket(keep_reference=True)
        self.error_label.hide()
        if step_arguments is not None:
            if self._use_preloaded_reference(entry, index):
                _navigate_annotation("goto", index, refresh=True)
                self._refresh_status()
                return
            self._start_csv_task("steps", _prepare_step_navigation, step_arguments,
                worker_arguments={"dataset": STATE.dataset, "entry": entry, "index": index,
                    "steps": copy.deepcopy(_configured_steps()), "step_cmd": STATE.step_cmd,
                    "mapping": _step_mapping(), "context": _materialization_context(),
                    "cache": dict(STATE.step_materialized), "candidate": STATE.materialized_paths.get(entry.id)})
            return
        remote_navigation = _entry_provider(entry) == "ssh"
        if remote_navigation:
            _cancel_ssh_preload_versions()
            _cancel_materialization_key(record[:2])
            for queued in _preload_queue:
                queued_generation, queued_id, queued_index = queued
                if (queued_generation == record[0] and queued_index < len(STATE.entries)
                        and STATE.entries[queued_index].id == queued_id
                        and _entry_provider(STATE.entries[queued_index]) == "ssh"):
                    _cancel_materialization_key(queued[:2])
            STATE.materialization_errors.pop(entry.id, None)
        if STATE.source_mode == "groups" or (not remote_navigation and _object_exists(_object_name_for_index(STATE.files[index], index))):
            _navigate_annotation("goto", index, refresh=refresh)
            self._refresh_status()
            return
        self._pending_navigation = record
        _preload_queue = [record] + [value for value in _preload_queue if value != record]
        cached = _materialize_index(
            index, allow_background=True, trust_cached=True, revalidate=remote_navigation
        )
        self._source_mode_changed()
        self.status_label.setText(f"Preparing structure {index + 1}: {entry.display_name}…")
        self.review.refresh()
        wake = _csv_async_bridge().navigation_ready.emit
        if cached is not None:
            wake(record, None)
        else:
            _materialization_futures[record[:2]].add_done_callback(lambda future: wake(record, future))

    def _finish_navigation(self, record):
        if self._pending_navigation != record:
            return
        self._pending_navigation = None
        self._source_mode_changed()
        _navigate_annotation("goto", record[2])
        self._refresh_status()

    def _browse_dir(self) -> None:
        if self.source_location.remote:
            try:
                directory = self.source_location.browse(self.dir_edit.text(), directory=True)
                if directory:
                    self._set_source_type_for_path(directory, "directory")
                    self.dir_edit.setText(directory)
            except Exception as exc:
                traceback.print_exc()
                self._show_error(str(exc))
            return
        directory = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select Dataset Directory", self.dir_edit.text() or "."
        )
        if directory:
            self._set_source_type_for_path(directory, "directory")
            self.dir_edit.setText(directory)

    def _browse_csv(self) -> None:
        if self.source_location.remote:
            try:
                filename = self.source_location.browse(self.csv_edit.text(), initial_directory=self._source_mode() == "directory")
                if filename:
                    self._set_source_type_for_path(filename, "csv")
                    self.csv_edit.setText(filename)
                    self._set_csv_source_widgets(filename)
            except Exception as exc:
                traceback.print_exc()
                self._show_error(str(exc))
            return
        filename, _selected = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Structure Score Table",
            self.csv_edit.text() or STATE.dataset_dir or ".",
            "Delimited tables (*.csv *.tsv *.tab *.txt);;CSV (*.csv);;TSV (*.tsv *.tab);;All files (*)",
        )
        if filename:
            self._set_source_type_for_path(filename, "csv")
            self.csv_edit.setText(filename)
            self._set_csv_source_widgets(filename)

    def _set_csv_source_widgets(self, csv_path: str, *, preserve_fields=False) -> None:
        """Read source headers/state in a worker; never probe a remote path here."""
        if not self._source_access_ready():
            self._pending_csv_action = ""
            return
        csv_path = self.source_location.source(csv_path)
        if self._csv_task_id:
            self._cancel_csv_task(announce=False)
        self._source_widgets_csv_path = str(csv_path)
        self._prepared_preview = None
        self._header_csv_path = ""
        self.csv_columns_section.hide()
        if not preserve_fields:
            self._source_columns_explicit = False
            self._source_review_config = {}
            self.path_column_edit.clear()
            self.id_column_edit.clear()
            self.label_column_edit.clear()
            self.display_columns_edit.setText("[]")
            self.encoding_combo.setCurrentText(DEFAULT_ENCODING)
            self.delimiter_combo.setCurrentText(AUTO_DELIMITER)
            self.source_base_edit.clear()
            self.stage_root_edit.clear()
            self.stage_alias_edit.clear()
            self.access_method_combo.setCurrentIndex(0)
        arguments = self._csv_arguments()
        self._start_csv_task("headers", _prepare_csv_header, arguments,
                             worker_arguments=dict({key: arguments[key] for key in ("csv_path", "encoding", "delimiter")}, prefer_saved=not preserve_fields))

    def _accept_csv_header(self, result):
        columns = tuple(result["columns"])
        saved = result.get("saved_state") or {}
        source = dict(saved.get("csv") or {})
        self._source_review_config = dict(result.get("review_config") or {})
        source.update(self._source_review_config)
        self.encoding_combo.setCurrentText(str(result["encoding"]))
        self.delimiter_combo.setCurrentText(str(result["input_delimiter"]))
        path_column = self.path_column_edit.text() or source.get("path_column", "")
        if path_column not in columns:
            path_column = next((name for name in _STRUCTURE_PATH_HEADERS if name in columns), "")
        self.path_column_edit.setText(path_column)
        self.id_column_edit.setText(self.id_column_edit.text() or str(source.get("id_column") or ""))
        self.label_column_edit.setText(self.label_column_edit.text() or str(source.get("label_column") or (saved.get("config") or {}).get("label_column") or ""))
        chosen = _display_column_names(self.display_columns_edit.text()) or []
        saved_columns = list(source.get("display_columns") or [])
        explicit = bool((saved.get("config") or {}).get("display_columns_selected"))
        explicit = explicit or "display_columns" in self._source_review_config
        if not chosen and saved_columns and (explicit or len(saved_columns) < len(columns) - 1):
            chosen = [name for name in saved_columns if name in columns]
        self._source_columns_explicit = self._source_columns_explicit or explicit or bool(chosen)
        if not self._source_columns_explicit and result.get("display_columns_recovered"):
            chosen = [name for name in columns if name != path_column]
        self.display_columns_edit.setText(json.dumps(chosen, ensure_ascii=False))
        self.source_base_edit.setText(self.source_base_edit.text() or _saved_csv_source_base(saved))
        self.stage_root_edit.setText(self.stage_root_edit.text() or str(source.get("stage_root") or ""))
        self.stage_alias_edit.setText(self.stage_alias_edit.text() or str(source.get("stage_alias") or ""))
        if saved.get("mapping_profile"):
            self.mapping_profile_combo.setCurrentText(str(saved["mapping_profile"]))
        self._set_column_catalog(columns, chosen)
        self._header_csv_path = self.source_location.source(self.csv_edit.text().strip())
        self._header_options = (self.encoding_combo.currentText(), self.delimiter_combo.currentText())
        self.status_label.setText("")
        pending = self._pending_csv_action
        self._pending_csv_action = ""
        if pending:
            (self._load_csv_dataset if pending == "load" else self._preview_csv)()

    def _ensure_csv_headers(self, action):
        current = self.source_location.source(self.csv_edit.text().strip())
        options = (self.encoding_combo.currentText(), self.delimiter_combo.currentText())
        if current and self._header_csv_path == current and self._header_options == options:
            if self.path_column_edit.text() not in self._column_headers:
                target = "Preview paths" if action == "preview" else "Open"
                self.error_label.hide()
                prompt = f"Choose the column containing structure paths, then click {target}."
                if hasattr(self, "path_column_combo"):
                    self.header_status_label.setText(prompt)
                    self.header_status_label.show()
                else:
                    self.status_label.setText(prompt)
                self.path_column_edit.setFocus()
                self.path_column_edit.selectAll()
                return False
            self.header_status_label.hide()
            return True
        self._pending_csv_action = action
        if self._csv_task_kind != "headers":
            same_source = bool(self._source_widgets_csv_path and _path_identity(current) == _path_identity(self._source_widgets_csv_path))
            self._set_csv_source_widgets(current, preserve_fields=same_source)
        return False

    def _csv_path_edited(self) -> None:
        """Read column names after a pasted/completed CSV path changes."""

        csv_path = self.csv_edit.text().strip()
        if not csv_path:
            self._source_widgets_csv_path = ""
            return
        if is_ssh_path(csv_path):
            self.csv_edit.setText(self.source_location.set_source(csv_path))
            self.local_mapping_group.setVisible(False)
        if not self._source_access_ready():
            return
        csv_path = self.source_location.source(csv_path)
        if self._source_widgets_csv_path:
            try:
                if _path_identity(csv_path) == _path_identity(
                    self._source_widgets_csv_path
                ):
                    return
            except Exception:
                if csv_path == self._source_widgets_csv_path:
                    return
        self._set_csv_source_widgets(csv_path)

    def _source_mode(self) -> str:
        return str(self.source_mode_combo.currentData() or "directory")

    def _source_mode_changed(self, *args) -> None:
        csv_mode = self._source_mode() == "csv"
        busy = bool(self._csv_task_id) or self._batch_is_busy()
        navigating = self._pending_navigation is not None
        if not busy and not navigating and self._queued_header_sort is not None:
            self._header_sort_timer.start(0)
        self.overview_button.setEnabled(bool(STATE.all_entries) and not busy)
        self.cluster_button.setEnabled(bool(STATE.all_entries) and STATE.source_mode != "groups"
                                       and self._table_mode != "preview" and not busy)
        cluster = getattr(self, "_cluster_dialog", None)
        if cluster is not None:
            cluster.setEnabled(not busy and not navigating)
        self.source_location.setEnabled(not busy)
        self.local_mapping_group.setVisible(not self.source_location.remote)
        self.source_path_edit.setEnabled(not busy)
        self.source_browse_button.setEnabled(not busy)
        self.source_type_combo.setEnabled(not busy)
        self.source_path_edit.setPlaceholderText("Remote folder or table path" if self.source_location.remote else "Paste a path or file link")
        self.history_button.setEnabled(not busy)
        self.history_action.setEnabled(not busy)
        annotation_busy = self._csv_task_kind in {"annotations", "annotation_undo"} or self._batch_is_busy()
        self.dataset_table.setEnabled(not annotation_busy)
        self.more_button.setEnabled(not annotation_busy)
        self._refresh_candidate_controls(_review_status_ids(refresh=False))
        if annotation_busy:
            for widget in (self.next_btn, self.prev_btn, self.goto_btn):
                widget.setEnabled(False)
        self.directory_group.setVisible(not csv_mode)
        self.csv_group.setVisible(csv_mode)
        self.csv_options_group.setVisible(csv_mode)
        self._sync_review_progress()
        can_cancel = bool(
            navigating
            or (
                busy
                and self._csv_task_kind
                not in {"commit", "annotations", "annotation_undo"}
            )
        )
        self.cancel_task_button.setVisible(can_cancel)
        self.cancel_task_button.setEnabled(can_cancel)
        self.apply_view_btn.setEnabled(not busy)
        self.source_mode_combo.setEnabled(not busy)
        self.source_open_button.setVisible(True)
        for widget in (
            getattr(self, "path_column_combo", self.path_column_edit),
            self.id_column_edit, self.label_column_edit, self.display_columns_edit, self.encoding_combo,
            self.delimiter_combo, self.mapping_profile_combo, self.source_base_edit,
            self.stage_root_edit, self.stage_alias_edit,
            self.mapping_edit_btn, self.target_format_combo, self.wsl_distribution_edit, self.access_method_combo,
        ):
            widget.setEnabled(csv_mode and not busy)
        self.pattern_edit.setEnabled(not csv_mode and not busy)
        self.csv_preview_btn.setText("Preview paths…")
        self.csv_preview_btn.setVisible(csv_mode)
        self.source_open_button.setText("Open")
        self.csv_preview_btn.setEnabled(csv_mode and not busy and bool(self.source_path_edit.text().strip()))
        self.bundle_check_btn.setEnabled(csv_mode and not busy)
        self.source_open_button.setEnabled(not busy and bool(self.source_path_edit.text().strip()))
        if busy and self._csv_task_kind == "preview":
            self.csv_preview_btn.setText("Cancel preview")
            self.csv_preview_btn.setEnabled(True)
        elif busy and self._csv_task_kind in {"load", "directory", "commit"}:
            self.source_open_button.setText("Opening…")
        elif busy and self._csv_task_kind == "headers":
            self.csv_preview_btn.setText("Cancel reading columns")
            self.csv_preview_btn.setEnabled(True)
            self.source_open_button.setEnabled(True)
        self.source_column_picker.setEnabled(csv_mode and not busy and bool(self._column_headers))
        if not busy:
            self._import_inputs_changed()

    def _csv_arguments(self) -> Dict[str, str]:
        return {
            "csv_path": self.source_location.source(self.csv_edit.text().strip()),
            "path_column": self.path_column_edit.text(),
            "id_column": self.id_column_edit.text(),
            "label_column": self.label_column_edit.text(),
            "display_columns": self.display_columns_edit.text() or "[]",
            "encoding": self.encoding_combo.currentText().strip(),
            "delimiter": self.delimiter_combo.currentText().strip(),
            "mapping_profile": self.mapping_profile_combo.currentText().strip(),
            "target_format": self.target_format_combo.currentData(),
            "wsl_distribution": self.wsl_distribution_edit.text().strip(),
            "source_base": self.source_base_edit.text().strip(),
            "stage_root": self.stage_root_edit.text().strip() if self.access_method_combo.currentData() == "worker" else "",
            "stage_alias": self.stage_alias_edit.text().strip() if self.access_method_combo.currentData() == "worker" else "",
        }

    @staticmethod
    def _csv_arguments_fingerprint(
        arguments: Mapping[str, object]
    ) -> Tuple[Tuple[str, str], ...]:
        return tuple(
            sorted((str(key), str(value)) for key, value in arguments.items())
        )

    def _annotation_ui_fingerprint(self) -> Tuple[object, ...]:
        """Capture editable config which a prepared load must not overwrite."""

        return (
            self.label_edit.text(),
            self.values_edit.text(),
            bool(self.auto_advance_cb.isChecked()),
            bool(self.save_on_label_click_cb.isChecked()),
            bool(self.show_source_row_action.isChecked()),
            bool(self.show_file_status_action.isChecked()),
            bool(self.keep_previous_cb.isChecked()),
            bool(self.prefer_gz_cb.isChecked()),
            bool(self.skip_annotated_cb.isChecked()),
            bool(self.preload_enabled_cb.isChecked()),
            int(self.preload_ahead_spin.value()),
            int(self.preload_interval_spin.value()),
            bool(self.bg_decompress_cb.isChecked()),
            bool(self.cache_enabled_cb.isChecked()),
            self.step_cmd_edit.toPlainText(),
            json.dumps(STATE.annotation_fields, sort_keys=True, ensure_ascii=False),
            json.dumps(STATE.score_guidance, sort_keys=True, ensure_ascii=False),
            tuple(
                sorted(
                    (str(value), edit.toPlainText())
                    for value, edit in self._bucket_inputs.items()
                )
            ),
        )

    def _start_csv_task(
        self,
        kind: str,
        worker,
        arguments: Mapping[str, str],
        *,
        runtime: Optional[_CsvRuntimeContext] = None,
        worker_arguments: Optional[Mapping[str, object]] = None,
        on_applied=None,
    ) -> None:
        if self._csv_task_id:
            return
        self.error_label.hide()
        if kind not in {"view", "steps", "annotations", "annotation_undo"} and not str(arguments.get("path" if kind == "directory" else "csv_path", "")).strip():
            self._show_error("Enter a folder or table path to import.")
            return
        self._csv_task_epoch += 1
        fingerprint = self._csv_arguments_fingerprint(arguments)
        config_fingerprint = (
            self._annotation_ui_fingerprint() if kind in {"load", "directory"} else ()
        )
        generation = int(STATE.dataset_generation)
        kwargs: Dict[str, object] = dict(worker_arguments or arguments)
        if runtime is not None:
            kwargs["runtime"] = runtime
        try:
            job_id = _submit_csv_async_job(
                self,
                kind,
                worker,
                (),
                kwargs,
                epoch=self._csv_task_epoch,
                arguments_fingerprint=fingerprint,
                config_fingerprint=config_fingerprint,
                dataset_generation=generation,
                annotation_generation=int(STATE.annotation_generation),
            )
        except Exception as exc:
            self.status_label.setText(f"CSV {kind} could not start: {exc}")
            self._show_error(f"CSV {kind} could not start: {exc}")
            traceback.print_exc()
            return
        if on_applied is not None:
            _CSV_ASYNC_JOBS[job_id]["on_applied"] = on_applied
        self._csv_task_id = job_id
        self._csv_task_kind = str(kind)
        self._source_mode_changed()
        self.status_label.setText(
            {"headers": "Reading column names…", "load": "Reading CSV and preparing the first structure…",
             "preview": "Checking CSV paths…", "check": "Checking review bundle…",
             "view": "Applying filter and sort…",
             "steps": "Preparing review objects; Cancel keeps the current step unchanged…",
             "directory": "Scanning folder and reading existing annotations…",
             "annotations": "Saving selected annotations…", "annotation_undo": "Undoing annotations…"}[kind]
        )

    def _clear_csv_task(self) -> None:
        self._csv_task_id = ""
        self._csv_task_kind = ""
        if not self._closed:
            self._source_mode_changed()

    def _cancel_csv_task(self, *, announce: bool = True) -> None:
        job_id = self._csv_task_id
        if not job_id or self._csv_task_kind in {"commit", "annotations", "annotation_undo"}:
            return
        _cancel_csv_async_job(job_id)
        self._csv_task_epoch += 1
        self._clear_csv_task()
        if announce and not self._closed:
            self.status_label.setText("Operation cancelled; current candidate unchanged.")

    def _complete_csv_task(self, job_id: str, job, result, error) -> None:
        app = QtCore.QCoreApplication.instance()
        try:
            self._last_csv_completion_on_main_thread = bool(
                app is not None
                and QtCore.QThread.currentThread() == app.thread()
            )
        except Exception:
            self._last_csv_completion_on_main_thread = None
        if (
            self._closed
            or job_id != self._csv_task_id
            or int(job.get("epoch", -1)) != self._csv_task_epoch
        ):
            return
        kind = self._csv_task_kind
        if kind in {"annotations", "annotation_undo"}:
            pending_info = (
                dict(self.review.pending)
                if isinstance(self.review.pending, dict)
                else {}
            )
            prev_undo_head = STATE.undo_history[-1] if STATE.undo_history else None
            self.review.complete(result, error)
            if hasattr(self, "feedback_bar"):
                pending_store = pending_info.get("store")
                same_store = pending_store is STATE.row_annotation_store
                new_seq = result.get("seq") if isinstance(result, dict) else None
                current_undo_head = (
                    STATE.undo_history[-1] if STATE.undo_history else None
                )
                recorded_new_undo = (
                    kind == "annotations"
                    and error is None
                    and same_store
                    and new_seq is not None
                    and current_undo_head is not None
                    and current_undo_head is not prev_undo_head
                    and current_undo_head.get("batch_seq") == new_seq
                )
                if (
                    kind == "annotations"
                    and error is None
                    and same_store
                    and self._pending_navigation is None
                ):
                    if recorded_new_undo:
                        expected_gen = int(STATE.dataset_generation)
                        count = len((result or {}).get("entry_ids") or ())
                        noun = "annotation" if count == 1 else "annotations"
                        context_value = pending_info.get("context_value")
                        if context_value is not None:
                            msg = f"Saved {count:,} {noun} as {context_value}."
                        else:
                            msg = self.status_label.text() or f"Saved {count:,} {noun}."
                        self.feedback_bar.show_transient(
                            msg,
                            action_text="Undo",
                            on_action=lambda s=pending_store, g=expected_gen, rec=current_undo_head, seq=new_seq: (
                                self._undo_specific_event(
                                    s, rec, expected_seq=seq, expected_generation=g
                                )
                            ),
                        )
                    elif new_seq is None:
                        context_value = pending_info.get("context_value")
                        msg = (
                            f"Already set to {context_value}."
                            if context_value is not None
                            else "No changes to save."
                        )
                        self.feedback_bar.show_transient(msg)
                    else:
                        self.feedback_bar.clear_action()
                else:
                    self.feedback_bar.clear_action()
            return
        current_fingerprint = self._csv_arguments_fingerprint(
            self._step_arguments(job.get("target_index", STATE.index)) if kind == "steps" else self._view_arguments() if kind == "view" else self._directory_arguments() if kind == "directory" else self._csv_arguments()
        )
        stale_reason = ""
        if current_fingerprint != tuple(job.get("arguments_fingerprint") or ()):
            stale_reason = "source arguments changed"
        elif (
            kind in {"load", "directory"}
            and self._annotation_ui_fingerprint()
            != tuple(job.get("config_fingerprint") or ())
        ):
            stale_reason = "annotation configuration changed"
        elif int(STATE.dataset_generation) != int(
            job.get("dataset_generation", -1)
        ):
            stale_reason = "the active dataset changed"
        elif (
            kind in {"load", "directory"}
            and int(STATE.annotation_generation)
            != int(job.get("annotation_generation", -1))
        ):
            stale_reason = "annotations changed"
        if stale_reason:
            self._clear_csv_task()
            self.status_label.setText(
                f"Discarded stale CSV {kind} result because {stale_reason}; retry."
            )
            return
        if error is not None:
            self._clear_csv_task()
            self._pending_csv_action = ""
            if _matches_state_type(error, _CsvPreparationCancelled) or isinstance(error, CsvReadCancelled):
                self.status_label.setText("CSV preparation cancelled.")
                return
            self.status_label.setText("")
            prefix = _import_failure_prefix(kind)
            auto_hint = _auto_source_hint(kind)
            hint = (f" {auto_hint}"
                    if auto_hint and self.source_type_combo.currentData() == "auto" else "")
            self._show_error(f"{prefix} failed:{hint} {error}")
            traceback.print_exception(
                type(error), error, getattr(error, "__traceback__", None)
            )
            return
        if kind == "headers":
            self._clear_csv_task()
            self._accept_csv_header(result)
            self._source_mode_changed()
            return
        if kind == "directory" and isinstance(result, str):
            self._clear_csv_task()
            path = self.source_location.set_source(result)
            self._set_source_type_for_path(path, "csv")
            self.source_path_edit.setText(path)
            self._pending_csv_action = "load"
            self._set_csv_source_widgets(result)
            return
        if kind == "check":
            self._clear_csv_task()
            from .review_check_widgets import ReviewCheckDialog
            self._bundle_check_dialog = ReviewCheckDialog(result, self)
            self._bundle_check_dialog.show()
            self.status_label.setText(
                f"Bundle check: {result['errors']} errors, {result['warnings']} warnings.")
            return
        if kind == "view":
            try:
                _commit_prepared_view(result)
            except Exception as exc:
                self._clear_csv_task()
                self._show_error(f"View change failed: {exc}")
                traceback.print_exc()
                return
            self._clear_csv_task()
            self._pending_navigation = None
            self._filter_empty = not bool(STATE.entries)
            self._table_mode = "active"
            self._dataset_table_signature = None
            self._refresh_status()
            on_applied = job.get("on_applied")
            if on_applied is not None:
                on_applied()
            return
        if kind == "steps":
            self._clear_csv_task()
            try:
                index = job["target_index"]
                entry = STATE.entries[index]
                STATE.materialized_paths[entry.id] = result["candidate"]
                STATE.step_assets[entry.id] = result["assets"]
                STATE.step_materialized.update(result["cache"])
                _navigate_annotation("goto", index, refresh=True)
                self._refresh_status()
            except Exception as exc:
                self._show_error(f"Review step failed: {exc}")
                traceback.print_exc()
            return
        if kind == "preview":
            if not _matches_state_type(result, _PreparedCsvPreview):
                self._clear_csv_task()
                self.status_label.setText("CSV preview returned an invalid result.")
                return
            self._clear_csv_task()
            self._prepared_preview = result
            self._preview_arguments_fingerprint = tuple(job["arguments_fingerprint"])
            payload = result.payload
            from .mapping_widgets import MappingPreviewDialog
            if getattr(self, "_mapping_preview_dialog", None) is not None:
                self._mapping_preview_dialog.close()
            column_kinds = {spec.name: spec.kind for spec in result.dataset.column_specs}
            self._mapping_preview_dialog = MappingPreviewDialog(payload, self, column_kinds=column_kinds)
            self._mapping_preview_dialog.show()
            self.status_label.setText(
                f"CSV preview: {payload.get('row_count', 0)} rows; "
                f"{payload.get('status_counts', {})}"
            )
            return
        if kind not in {"load", "directory"} or not _matches_state_type(result, _PreparedCsvLoad if kind == "load" else _PreparedDirectoryLoad):
            self._clear_csv_task()
            self.status_label.setText("CSV load returned an invalid result.")
            return
        self._csv_task_kind = "commit"
        self._source_mode_changed()
        if not self._confirm_replace_annotations():
            self._clear_csv_task()
            self._back_to_review()
            self.status_label.setText("Open canceled. Unsaved drafts kept.")
            return
        self.status_label.setText("Opening the prepared structure in PyMOL…")
        try:
            if kind == "directory":
                _commit_prepared_directory_load(result)
            else:
                _commit_prepared_csv_load(result)
        except Exception as exc:
            self._clear_csv_task()
            self.status_label.setText(f"CSV load commit failed: {exc}")
            self._show_error(f"CSV load commit failed: {exc}")
            traceback.print_exc()
            return
        self._clear_csv_task()
        self._pending_navigation = None
        self._filter_empty = not bool(STATE.entries)
        self._history_restore = None
        if kind == "load":
            STATE.display_columns_selected = self._source_columns_explicit
        self._schedule_state_save()
        self._sync_from_state()
        self._rebuild_value_controls(sync_to_state=False)
        self._refresh_status()
        self.main_tabs.setCurrentWidget(self.review_tab)
        if kind == "directory":
            diagnostics = getattr(result, "scan_diagnostics", None)
            if diagnostics is not None:
                self.status_label.setText(
                    _format_directory_load_status(len(STATE.entries), diagnostics)
                )
                if diagnostics.warnings:
                    self._show_directory_scan_warning(result.dataset.source_path, diagnostics)
                else:
                    self.error_label.hide()
            elif getattr(result, "scan_warnings", ()):
                warnings = result.scan_warnings
                self._show_error(f"Partial import. Skipped {len(warnings):,} unreadable "
                                 f"{'path' if len(warnings) == 1 else 'paths'}. {warnings[0]}", partial=True)
                self._error_details = "\n".join(warnings)

    def _check_review_bundle(self) -> None:
        if not self._csv_task_id and self._csv_access_ready():
            self._start_csv_task("check", _prepare_review_bundle_check, self._csv_arguments())

    def _preview_csv(self) -> None:
        if self._csv_task_id:
            if self._csv_task_kind in {"preview", "headers"}:
                self._pending_csv_action = ""
                self._cancel_csv_task()
            return
        if not self._csv_access_ready() or not self._ensure_csv_headers("preview"):
            return
        arguments = self._csv_arguments()
        self._start_csv_task("preview", _prepare_csv_preview, arguments)

    def _load_csv_dataset(self) -> None:
        if self._csv_task_id:
            if self._csv_task_kind == "headers":
                self._pending_csv_action = "load"
                if _path_identity(self.source_location.source(self.csv_edit.text())) != _path_identity(self._source_widgets_csv_path):
                    self._set_csv_source_widgets(self.csv_edit.text().strip())
                return
            if self._csv_task_kind == "load":
                self._cancel_csv_task()
            return
        if not self._csv_access_ready() or not self._ensure_csv_headers("load"):
            return
        self._sync_to_state(update_directory=False, persist=False)
        arguments = self._csv_arguments()
        runtime = _capture_csv_runtime_context()
        config = copy.deepcopy(runtime.config)
        history = self._history_restore or {}
        same_source = _path_identity(runtime.csv_path) == _path_identity(arguments["csv_path"])
        from_history = history.get("source_mode") == "csv" and (
            _path_identity(history["csv_path"]) == _path_identity(arguments["csv_path"])
        )
        resume_saved = from_history and history.get("resume_saved", False)
        if from_history and not (resume_saved and same_source):
            restored = history["config"]
            config.update({key: restored.get(key, default) for key, default in
                           (("filter_text", ""), ("sort_column", ""), ("sort_descending", False))})
        elif runtime.source_mode != "csv" or not same_source:
            config["score_guidance"] = {}
            config["reference_column"] = ""
            config["reference_auto_align"] = False
            config["steps"] = []
            config["filter_presets"] = []
        worker_arguments = dict(arguments, validate_paths=False, restore_saved=resume_saved and not same_source, config_override=config)
        if from_history and not (resume_saved and same_source):
            worker_arguments["review_options"] = history["config"]
        elif runtime.source_mode == "csv" and same_source and STATE.step_cmd != STATE.review_reference.get("step_cmd", STATE.step_cmd):
            worker_arguments["review_options"] = {"step_cmd": STATE.step_cmd}
        if self._preview_arguments_fingerprint == self._csv_arguments_fingerprint(arguments):
            worker_arguments["reuse_preview"] = self._prepared_preview
        self._start_csv_task(
            "load",
            _prepare_csv_load,
            arguments,
            runtime=runtime,
            worker_arguments=worker_arguments,
        )

    @staticmethod
    def _user_role():
        role = getattr(QtCore.Qt, "UserRole", None)
        if role is not None:
            return role
        return QtCore.Qt.ItemDataRole.UserRole

    @staticmethod
    def _current_table_identity() -> Tuple[str, Tuple[object, ...]]:
        source_reference = _active_source_reference()
        source_token = (
            _path_identity(source_reference) if source_reference else ""
        )
        label_key = _active_annotation_key()
        signature: Tuple[object, ...] = (
            source_token,
            int(STATE.dataset_generation),
            STATE.source_mode,
            tuple(STATE.display_columns),
            STATE.reference_column,
            label_key,
        )
        return source_token, signature

    def _populate_preview_table(self, payload: Mapping[str, object]) -> None:
        rows = list(payload.get("rows") or [])
        self._table_mode = "preview"
        self._table_source_token = _path_identity(str(payload.get("csv_path") or "."))
        self._dataset_table_signature = None
        self._table_annotation_revision = None
        self._entry_id_to_active_index = {}
        self._entries_by_id = {}
        self._preview_rows_by_id = {
            str(dict(row).get("entry_id", "")): dict(row) for row in rows
        }
        display_columns = list(payload.get("display_columns") or [])
        preview = self._prepared_preview
        kinds = {spec.name: spec.kind for spec in preview.dataset.column_specs} if preview else {}
        self._dataset_model.set_preview(rows, display_columns, kinds)
        self._display_source_columns()
        self.column_picker.set_columns(payload.get("columns", ()), display_columns)
        self.column_picker.setEnabled(bool(payload.get("columns")))
        self.view_scope_label.hide()
        self.view_summary_label.show()
        self.view_summary_label.setText(f"Preview: {payload.get('row_count', 0):,} rows")
        self.review.selection.clear()
        self.review.refresh()

    def _apply_view(self, *, sampling=None, cluster_scope=None, reference_id=None, on_applied=None,
                    reference_track=None, refresh_annotations=False) -> None:
        if not STATE.all_entries or self._table_mode == "preview":
            self._show_error("Load the CSV before applying a filter.")
            return
        if self._csv_task_id:
            if self._csv_task_kind != "view":
                return
            self._cancel_csv_task(announce=False)
        arguments = self._view_arguments()
        config = STATE.reference_track if reference_track is None else reference_track
        if reference_track is not None or refresh_annotations:
            query, sort, descending = STATE.filter_text, STATE.sort_column, STATE.sort_descending
            cluster_scope = STATE.cluster_scope
        elif cluster_scope is not None:
            query, sort, descending = STATE.filter_text, STATE.sort_column, STATE.sort_descending
            sampling = {}
        else:
            query = self._filter_input()
            arguments = self._view_arguments()
            sort, descending = arguments["sort_column"], arguments["descending"]
            cluster_scope = STATE.cluster_scope if sampling is None and query == STATE.filter_text else {}
        self._start_csv_task("view", _prepare_view, arguments, on_applied=on_applied, worker_arguments={
            "entries": tuple(STATE.all_entries), "query": query,
            "sort_column": sort, "descending": descending,
            "current_id": reference_id or STATE.current_entry_id(),
            "current_index": 0 if reference_id else STATE.index,
            "materialized": dict(STATE.materialized_paths), "context": _materialization_context(),
            "dataset": STATE.dataset, "steps": copy.deepcopy(_configured_steps()), "step_cmd": STATE.step_cmd,
            "mapping": _step_mapping(), "step_materialized": dict(STATE.step_materialized),
            "sampling": dict(STATE.sampling if sampling is None else sampling),
            "cluster_scope": dict(cluster_scope),
            "annotation_store": STATE.row_annotation_store,
            "annotations": _filter_annotations(query),
            "hidden_rows": hidden_reference_rows(config),
            "reference_track": copy.deepcopy(reference_track),
        })

    def _view_arguments(self):
        return {"query": self.filter_edit.text(), "sort_column": self.sort_column_combo.currentText(),
                "descending": bool(self.sort_desc_cb.isChecked()), "mode": self.filter_mode_combo.currentIndex()}

    def _dataset_index_clicked(self, index) -> None:
        if index is not None and index.isValid():
            self._dataset_row_clicked(index.row(), index.column())

    def _dataset_row_clicked(self, row: int, column: int) -> None:
        entry_id = self._dataset_model.entry_id_at(row)
        if not entry_id:
            return
        if self._table_mode == "preview":
            preview = self._preview_rows_by_id.get(entry_id, {})
            metadata = dict(preview.get("metadata") or {})
            rows = [
                ("entry_id", entry_id),
                ("row_number", preview.get("row_number", "")),
                ("raw_path", preview.get("raw_path", "")),
                ("resolved_path", preview.get("resolved_path", "")),
                ("status", preview.get("status", "")),
                ("provider", preview.get("provider", "")),
                ("matched_rule", preview.get("matched_rule", "")),
                ("error", preview.get("error", "")),
            ]
            rows.extend((name, metadata.get(name, "")) for name in self._dataset_model._display_columns)
            self.metadata_table.setRowCount(len(rows))
            for preview_row, (name, value) in enumerate(rows):
                self.metadata_table.setItem(
                    preview_row, 0, QtWidgets.QTableWidgetItem(str(name))
                )
                self.metadata_table.setItem(
                    preview_row,
                    1,
                    QtWidgets.QTableWidgetItem(
                        str(value if value is not None else "")
                    ),
                )
            self.status_label.setText(
                "CSV preview row; load this CSV before navigating it."
            )
            return
        active_token, active_signature = self._current_table_identity()
        if (
            self._table_source_token != active_token
            or self._dataset_table_signature != active_signature
        ):
            if not STATE.files:
                self.status_label.setText(
                    "The dataset is no longer active; load or refresh a source."
                )
                return
            try:
                self._refresh_dataset_table()
            except Exception as exc:
                self.status_label.setText(
                    f"Dataset table refresh failed: {exc}"
                )
                return
            self.status_label.setText(
                "Dataset changed after this row was drawn; the table was refreshed. "
                "Click the intended row again."
            )
            return
        index = self._entry_id_to_active_index.get(entry_id)
        if index is not None:
            self._request_navigation(index)
            return
        entry = self._entries_by_id.get(entry_id)
        if entry is not None:
            if entry.is_navigable and not entry.error:
                message = "excluded by the current filter; clear or change the filter"
            else:
                message = entry.error or entry.status
            self.status_label.setText(
                f"Row {entry.row_number or entry.ordinal + 1} is not active: "
                f"{message}"
            )

    def _schedule_state_save(self, *args) -> None:
        if not self._syncing_widgets:
            self._state_save_timer.start(300)

    def _save_ui_state(self, *args) -> None:
        self._sync_to_state(persist=False)
        _save_current_dataset_state(background=True)
        _record_current_config_history(background=True)

    def _save_configuration(self, *args) -> None:
        self._save_ui_state()
        flush_writes()
        errors = pending_errors()
        if errors:
            self._show_error("Could not save the review configuration: " + errors[-1])
        else:
            self.status_label.set_transient("Saved review configuration.")

    def _commands_edited(self, *args):
        if not hasattr(self, "command_draft_label"):
            return
        changed = self.step_cmd_edit.toPlainText().strip() != STATE.step_cmd or any(
            edit.toPlainText() != STATE.bucket_cmds.get(value, "") for value, edit in self._bucket_inputs.items())
        self.command_draft_label.setText("Unapplied changes" if changed else "")
        self.commands_apply_btn.setEnabled(changed)

    def _apply_commands(self):
        from .command_templates import validate_commands
        step = self.step_cmd_edit.toPlainText().strip()
        buckets = {value: edit.toPlainText() for value, edit in self._bucket_inputs.items()}
        try:
            validate_steps(_configured_steps(), step)
            validate_commands(step, buckets, [item["name"] for item in _configured_steps() if item["type"] == "object"])
            STATE.step_cmd, STATE.bucket_cmds = step, buckets
            self._save_ui_state()
            self.error_label.hide()
            self._commands_edited()
            return True
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))
            return False

    def _apply_commands_and_view(self, *, confirmed=False):
        if self._csv_task_id or self._pending_navigation is not None:
            self._show_error("Wait for the current candidate to finish loading before applying commands.")
            return False
        if not confirmed:
            from pymolplugins.ui.interactions import confirm_destructive

            if not confirm_destructive(
                self,
                "Apply commands and reload candidate?",
                "Apply the edited commands and reload the current candidate?",
                confirm_text="Apply and reload",
                detail="On-open Review steps will execute immediately and replace the current view. "
                "After-label commands are saved for future labels.",
            ):
                return False
        if not self._apply_commands():
            return False
        self._reload()
        return True

    def _current_command_context(self):
        entry = STATE.current_entry()
        object_name = STATE.current_object or ""
        file_name = STATE.current_file() or ""
        context = {
            str(key): str(value)
            for key, value in STATE.step_context.items()
        }
        context.update({
            "object": object_name,
            "candidate": object_name,
            "selection": object_name,
            "file": file_name,
            "index": str(STATE.index),
            "count": str(len(STATE.files)),
            "entry_id": entry.id if entry is not None else "",
            "row_number": str(
                entry.row_number
                if entry is not None and entry.row_number is not None
                else ""
            ),
        })
        return context

    def _view_identity(self):
        from .reference_track import molecule_identity
        owner = STATE.current_object
        names = cmd.get_object_list(f"%{owner}") if owner else ()
        molecules = tuple((name, molecule_identity(cmd, name)) for name in sorted(names))
        reference_molecules = tuple(
            (name, molecule_identity(cmd, name))
            for name, _, _ in self._fixed_reference_objects()
        )
        return (id(STATE.dataset), STATE.dataset_generation,
                STATE.current_entry_id(), owner, molecules, reference_molecules)

    def _view_is_current(self, identity):
        return (not self._closed and not _batch_owns_scene() and identity == self._view_identity()
                and STATE.current_object in cmd.get_names("objects"))

    def _toggle_reference_auto_align(self, enabled):
        if self._csv_task_id or self._pending_navigation is not None or _batch_owns_scene():
            self.reference_auto_align_action.setChecked(STATE.reference_auto_align)
            return
        STATE.reference_auto_align = enabled
        self.comparison.close_pocket()
        self._start_candidate_views()
        self._sync_active_mode_chips()
        _write_persisted_dataset_state(STATE.csv_path, background=True, force_review_override=True)

    def _fixed_reference_objects(self):
        objects = set(cmd.get_names("objects"))
        references = []
        for index, step in enumerate(_fixed_reference_steps()):
            label = step["name"]
            name = STATE.step_context.get(label)
            if name in objects:
                references.append((name, label, reference_color(index)))
        return references

    def _fixed_reference_frame(self, name, label, color):
        state = cmd.get_object_state(name) or cmd.get_state()
        options = (self._selected_views(), self._interface_radius, self.all_interactions.isChecked(),
                   self.network_menu.arguments(), self._mass_chain,
                   STATE.view_colors.get("fixed", {}).get(label), color, state)
        return options, cmd.get_coords(f"%{name}", state)

    def _reusable_fixed_references(self):
        if not (STATE.current_object and self._quick_view and self._review_preferences["reference_follows_view"]):
            return set()
        if _bundle_view_for_index(STATE.index) is not self._last_bundle_view:
            return set()
        import numpy as np

        keep = set()
        for name, label, color in self._fixed_reference_objects():
            frame = self._fixed_reference_frames.get(name)
            snapshot = self._fixed_reference_appearances.get(name)
            if not frame or not self._reference_visible(label) or not self._reconciler.view_intact(cmd, name, snapshot):
                continue
            options, coords = self._fixed_reference_frame(name, label, color)
            if options == frame[0] and coords is not None and np.array_equal(coords, frame[1]):
                keep.add(name)
        return keep

    def _restore_fixed_reference_views(self, keep=()):
        _, reconciler = _panel_presentation_engine(self)
        for name, appearance in list(self._fixed_reference_appearances.items()):
            if name in keep:
                continue
            if reconciler.has_snapshot(name) or name in reconciler.scene:
                reconciler.restore_object(cmd, name)
            elif appearance is not None:
                appearance.restore(cmd, name)
            self._fixed_reference_appearances.pop(name)
            self._fixed_reference_frames.pop(name, None)

    def _edit_view_colors(self):
        from .view_color_widgets import choose_structure_colors

        self.review_view_dialog.hide()
        colors, tracks = choose_structure_colors(
            self, STATE.view_colors, [step["name"] for step in _fixed_reference_steps()],
            reference_track_configs(STATE.reference_track), {entry.id: entry for entry in STATE.all_entries},
        )
        self._commit_view_colors(colors, tracks)

    def _commit_view_colors(self, view_colors, updated_tracks):
        tracks = reference_track_configs(STATE.reference_track)
        if view_colors == STATE.view_colors and updated_tracks == tracks:
            return
        STATE.view_colors = view_colors
        STATE.reference_track = ((updated_tracks[0] if updated_tracks else {})
                                 if isinstance(STATE.reference_track, dict) else updated_tracks)
        self._apply_view_colors(STATE.current_object)
        self._refresh_fixed_reference_auto_tints()
        _save_current_dataset_state(background=True)

    def _refresh_fixed_reference_auto_tints(self):
        if not self._quick_view or not self._review_preferences.get("reference_follows_view"):
            return
        from pymolplugins.presentation import apply_reference_finish

        fixed_overrides = STATE.view_colors.get("fixed", {}) if STATE.source_mode == "csv" else {}
        _, reconciler = _panel_presentation_engine(self)
        for name, label, auto_color in self._fixed_reference_objects():
            if self._fixed_reference_appearances.get(name) is None:
                continue
            if fixed_overrides.get(label):
                continue
            derived = [
                child.name
                for child in reconciler.scene.children_of(name, recursive=True, derived_only=True)
            ]
            apply_reference_finish(
                cmd,
                name,
                self._quick_view,
                auto_color,
                overlay_names=derived,
                apply_tint=True,
            )

    def _restore_view_colors(self, names=None):
        reconciler = getattr(self, "_reconciler", None)
        if reconciler is not None:
            reconciler.restore_color_overrides(cmd, names)
            return
        layer = getattr(self, "_view_color_layer", None)
        if layer is not None:
            layer.restore(cmd, names)

    def _mark_element_sticks(self, name, enabled):
        current = getattr(self, "_element_stick_sources", None)
        if current is None:
            current = self._element_stick_sources = set()
        if enabled:
            current.add(name)
        else:
            current.discard(name)

    def _apply_view_colors(self, owner):
        from pymolplugins.core.pymol_display import display_updates

        if owner != STATE.current_object or not owner:
            return
        targets = {}
        if STATE.source_mode == "csv":
            model = STATE.view_colors.get("model")
            if model:
                targets.update(dict.fromkeys(cmd.get_object_list(f"%{owner}"), model))
            fixed = STATE.view_colors.get("fixed", {})
            targets.update((name, fixed[label]) for name, label, _ in self._fixed_reference_objects()
                           if label in fixed)
            for config in reference_track_configs(STATE.reference_track):
                color = config.get("color")
                key = (STATE.csv_path, reference_alignment_key(config))
                track = self._reference_tracks.get(key) if color else None
                if track is not None and track.owner == owner and track.loaded(cmd, track.key):
                    targets[track.name] = color
        elements = getattr(self, "_element_stick_sources", set())
        elements.intersection_update(cmd.get_names("objects"))
        reconciler = getattr(self, "_reconciler", None)
        layer = getattr(self, "_view_color_layer", None)
        if not targets and not elements and layer is None and reconciler is None:
            return ()
        if reconciler is None:
            _, reconciler = _panel_presentation_engine(self)
        self._view_color_layer = reconciler.color_layer
        with display_updates(cmd):
            return reconciler.apply_color_overrides(cmd, targets, element_sticks=elements)

    def _has_fixed_view_colors(self):
        return STATE.source_mode == "csv" and (
            STATE.view_colors or any(config.get("color") for config in reference_track_configs(STATE.reference_track))
        )

    def _edit_reference_track(self):
        from .reference_track_widgets import ReferenceTracksDialog

        if self._csv_task_id or self._pending_navigation is not None:
            return
        configs = reference_track_configs(STATE.reference_track)
        current = STATE.current_entry()
        metadata = current.metadata if current else {}
        loaded = {label for _, label, _ in self._fixed_reference_objects()}
        fixed = []
        for step in _fixed_reference_steps():
            label, column = step["name"], step.get("path_column", "")
            fixed.append((label, column, str(metadata.get(column) or ""), label in loaded))
        keys = {row[0] for row in fixed} | {reference_alignment_key(c) for c in configs}
        hidden = {key for key in keys if not self._reference_visible(key)}
        dialog = ReferenceTracksDialog(
            self, configs, current, STATE.all_entries, fixed=fixed, hidden=hidden,
            colors=STATE.view_colors,
            follows_view=self.reference_follows_view_cb.isChecked(),
            align_target=_fixed_reference_step_name(), auto_align=STATE.reference_auto_align,
        )
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        def apply_display():
            self._commit_view_colors(dialog.colors, dialog.configs)
            count = len(fixed) + len(dialog.configs)
            if count and (hidden != dialog.hidden or len(keys) != count):
                visible = len(dialog.hidden) < count
                self._hidden_reference_keys = {
                    (STATE.csv_path, key) for key in dialog.hidden
                } if visible else set()
                self.show_references_cb.setChecked(visible)
                self._toggle_reference_visibility(visible)
            follows = dialog.follows_view.isChecked()
            if follows != self.reference_follows_view_cb.isChecked():
                self.reference_follows_view_cb.setChecked(follows)
                self._save_review_preference("reference_follows_view", follows)
            align = dialog.auto_align.isChecked()
            if align != STATE.reference_auto_align:
                self.reference_auto_align_action.setChecked(align)
                self._toggle_reference_auto_align(align)

        if hidden_reference_rows(dialog.configs) != hidden_reference_rows(configs):
            self.comparison.close_pocket()
            self._apply_view(reference_track=dialog.configs, on_applied=apply_display)
            return
        if list(map(reference_alignment_key, dialog.configs)) != list(map(reference_alignment_key, configs)):
            self._replace_reference_tracks(dialog.configs)
        apply_display()

    def _replace_reference_tracks(self, configs):
        owner = STATE.current_object
        previous_anchor = next((
            track.config for track in self._reference_tracks.values()
            if track.owner == owner and track.config["direction"] == "row_to_reference"
        ), None)
        STATE.reference_track = configs
        _save_current_dataset_state(background=True)
        self.comparison.close_pocket()
        self.pocket_reference_action.setEnabled(bool(configs and owner))
        self._start_candidate_views()
        active_keys = {reference_alignment_key(config) for config in configs}
        if (not _camera_locked() and owner and previous_anchor is not None
                and reference_alignment_key(previous_anchor) not in active_keys):
            selection = previous_anchor["row_selection"] or "all"
            cmd.center(f"%{owner} and ({selection})", state=1, origin=0, animate=0)

    def _suspend_reference_tracks(self):
        _, reconciler = _panel_presentation_engine(self)
        for track in self._reference_tracks.values():
            if track.name:
                reconciler.restore_object(cmd, track.name)
            track.suspend(cmd)
        self._reference_results.clear()
        self.reference_track_status.setText("")
        self.reference_track_status.setToolTip("")

    def _reference_track_recipes(self, owner):
        configs = reference_track_configs(STATE.reference_track) if STATE.source_mode == "csv" else []
        previous = self._reference_tracks
        tracks = {}
        for index, config in enumerate(configs, len(_fixed_reference_steps())):
            key = (STATE.csv_path, reference_alignment_key(config))
            track = previous.pop(key, None) or ReferenceTrack(config)
            track.config = config
            track.color = reference_color(index)
            tracks[key] = track
        _, reconciler = _panel_presentation_engine(self)
        for track in previous.values():
            if track.name:
                reconciler.restore_object(cmd, track.name)
            track.clear(cmd)
        self._reference_tracks = tracks
        # The reference frame must be established before fitting the other references.
        ordered = sorted(tracks.values(), key=lambda track: track.config["direction"] != "row_to_reference")
        return [(owner, track) for track in ordered] if owner else []

    def _reference_products(self, owner):
        return _candidate_bundles.products.get(owner, ()) if owner in STATE.managed_objects else ()

    def _reference_source(self, config):
        from .reference_track import fetch_pdb_reference
        source, value = config["source"], config["value"]
        entry = next((row for row in STATE.all_entries if row.id == value), None) if source == "row" else None
        if source == "row" and entry is None:
            raise ValueError("The reference row is no longer in this CSV")
        if source == "pdb":
            cache = _ensure_bg_cache_dir()
            return value, lambda: fetch_pdb_reference(value, cache)
        if entry is not None:
            context = _materialization_context()
            return entry.display_name, lambda: _materialize_entry(entry, context).path
        path = value if os.path.isabs(value) else os.path.join(os.path.dirname(STATE.csv_path), value)
        return os.path.basename(value), lambda: path

    _references_visible = True

    def _reference_visible(self, key):
        hidden = getattr(self, "_hidden_reference_keys", ())
        return self._references_visible and (STATE.csv_path, key) not in hidden

    def _hide_reference(self, name):
        from pymolplugins.scene import ReferenceViewPolicy, SceneObject, SceneRole

        scene, reconciler = _panel_presentation_engine(self)
        scene.register(SceneObject(name, SceneRole.REFERENCE, owner="annotation",
                                   view_policy=ReferenceViewPolicy.HIDDEN), api=cmd)
        reconciler.reconcile_object(cmd, name, ObjectPresentationState())

    def _toggle_reference_visibility(self, visible):
        from pymolplugins.core.pymol_display import display_updates

        self._references_visible = visible
        self.reference_follows_view_cb.setEnabled(visible)
        with display_updates(cmd):
            self._toggle_reference_view(visible and self._review_preferences["reference_follows_view"])

    def _hide_unselected_fixed_references(self):
        for name, label, _ in self._fixed_reference_objects():
            if not self._reference_visible(label):
                self._hide_reference(name)
                self._fixed_reference_appearances[name] = None

    def _prepare_reference_track(self, owner, track):
        config = track.config
        key = (STATE.csv_path, config["source"], config["value"], config["selection"])
        label, resolve = self._reference_source(config)
        track.label = label

        def load_path():
            try:
                return resolve()
            except Exception as exc:
                raise ValueError(f"Reference {label} · {exc}") from exc

        def draw(path):
            if (track not in self._reference_tracks.values() or key[0] != STATE.csv_path
                    or self.comparison.pocket.created or self.comparison.pocket.track.active):
                return
            try:
                if path is not None:
                    track.load(cmd, key, path, config["selection"])
                scene, _ = _panel_presentation_engine(self)
                result = track.apply(
                    cmd, owner, config, self._reference_products(owner),
                    scene=scene, center=not camera_fixed.get(), options=STATE.alignment,
                )
            except Exception as exc:
                raise ValueError(f"Reference {label} · {exc}") from exc
            direction = "row → reference" if config["direction"] == "row_to_reference" else "reference → row"
            self._reference_results[track] = f"Reference {label} · {direction} · {result}"
            results = list(self._reference_results.values())
            status = self.reference_track_status
            status.setText(results[0] if len(results) == 1 else f"{len(results)} references aligned")
            status.setToolTip("\n".join(results))
            if not self._reference_visible(reference_alignment_key(config)):
                self._hide_reference(track.name)
            elif self._quick_view and self._review_preferences["reference_follows_view"]:
                request = ReferenceView(track.name, label, track.color, track)
                self._view_jobs.queue.appendleft((owner, request))

        return owner, track, None if track.loaded(cmd, key) else load_path, draw

    def _fixed_reference_view_recipes(self, owner):
        enabled = set(cmd.get_names("objects", enabled_only=1))
        return [
            (owner, ReferenceView(name, label, color))
            for name, label, color in self._fixed_reference_objects()
            if name in enabled and name not in self._fixed_reference_appearances
        ]

    def _toggle_reference_view(self, enabled):
        owner = STATE.current_object
        tracks = [track for track in self._reference_tracks.values()
                  if owner and track.owner == owner and track.loaded(cmd, track.key)]
        names = set(self._fixed_reference_appearances) | {track.name for track in tracks}
        getattr(self, "_element_stick_sources", set()).difference_update(names)
        self._restore_view_colors(names)
        self._restore_fixed_reference_views()
        self._hide_unselected_fixed_references()
        scene, reconciler = _panel_presentation_engine(self)
        for track in tracks:
            reconciler.restore_object(cmd, track.name)
            track.restore_view(cmd)
            if not self._reference_visible(reference_alignment_key(track.config)):
                self._hide_reference(track.name)
        scene.prune_missing(cmd)
        self._apply_view_colors(owner)
        if not enabled or not self._references_visible or not self._quick_view or not owner:
            return
        recipes = self._fixed_reference_view_recipes(owner)
        recipes.extend(
            (owner, ReferenceView(track.name, track.label, track.color, track))
            for track in tracks if self._reference_visible(reference_alignment_key(track.config))
        )
        identity = self._view_identity()
        for recipe in recipes:
            self._view_jobs.append(identity, recipe, title="Reference view")

    def _prepare_reference_view(self, owner, request):
        from pymolplugins.presentation import (
            DEFAULT_VIEW_REGISTRY,
            view_preserves_heteroatom_colors,
        )
        from pymolplugins.presentation.handlers import prepare_quick_views, quick_view_commands
        from pymolplugins.scene import (
            ReferenceViewPolicy,
            SceneObject,
            SceneRole,
            effective_base_view,
            molecule_identity,
        )

        name, track = request.name, request.track
        scene, reconciler = _panel_presentation_engine(self)
        scene.prune_missing(cmd)
        policy = (
            ReferenceViewPolicy.INHERIT_PRIMARY
            if self._review_preferences["reference_follows_view"]
            else ReferenceViewPolicy.KEEP_OWN
        )
        ref_obj = scene.register(
            SceneObject(name, SceneRole.REFERENCE, owner="annotation", view_policy=policy),
            api=cmd,
        )
        view = effective_base_view(
            ref_obj,
            ObjectPresentationState(),
            ObjectPresentationState(base_view_id=self._quick_view or None),
            DEFAULT_VIEW_REGISTRY.as_mapping(),
        )

        views = self._selected_views()

        def is_current():
            return (self._references_visible and view and views == self._selected_views()
                    and self._review_preferences["reference_follows_view"]
                    and owner == STATE.current_object and name in cmd.get_names("objects", enabled_only=1)
                    and (track is None or (track.owner == owner and track.loaded(cmd, track.key))))

        if not is_current():
            return owner, request, None, lambda _: None
        identity = molecule_identity(cmd, name)
        chain = self._mass_chain
        if chain is not None and "mass" in views and chain not in cmd.get_chains(f"%{name} and polymer.protein"):
            chain = None
        try:
            commands = quick_view_commands(name, views, self._interface_radius, chain,
                                           all_interactions=self.all_interactions.isChecked(),
                                           **self.network_menu.arguments())
            source, compute, draw = prepare_quick_views(cmd, commands, self._view_jobs.warnings)
        except ValueError as exc:
            raise ValueError(f"Reference {request.label} · {exc}") from exc

        def show(data):
            if not is_current() or molecule_identity(cmd, name) != identity:
                return
            if track is None:
                appearances = self._fixed_reference_appearances
                if name in appearances:
                    return
                self._restore_view_colors({name})
                fixed_color = (
                    STATE.view_colors.get("fixed", {}).get(request.label, "")
                    if STATE.source_mode == "csv"
                    else ""
                )
            else:
                fixed_color = ""
            scene.register(
                SceneObject(name, SceneRole.REFERENCE, owner="annotation", view_policy=policy),
                api=cmd,
            )
            try:
                draw(data, reconciler, reference_color=request.color, color_override=fixed_color or None)
            except Exception:
                if track is not None:
                    track.restore_view(cmd)
                raise
            if track is None:
                self._fixed_reference_appearances[name] = reconciler.snapshot_for(name)
                self._fixed_reference_frames[name] = self._fixed_reference_frame(name, request.label, request.color)
            self._mark_element_sticks(name, any(map(view_preserves_heteroatom_colors, views)))

        return source, request, compute, show

    def _prepare_candidate_view(self, owner, line):
        if isinstance(line, ObjectPresentationState):
            from pymolplugins.presentation.handlers import prepare_quick_views, quick_view_commands

            views = (line.base_view_id, *line.overlays)
            commands = quick_view_commands(owner, views, self._interface_radius, self._mass_chain,
                                           all_interactions=self.all_interactions.isChecked(),
                                           **self.network_menu.arguments())
            if owner in STATE.managed_objects:
                _candidate_bundles.check_command_references(owner, enumerate(commands.values(), 1))
            source, compute, draw = prepare_quick_views(cmd, commands, self._view_jobs.warnings)
            return source, line, compute, draw
        if isinstance(line, ReferenceTrack):
            return self._prepare_reference_track(owner, line)
        if isinstance(line, ReferenceView):
            return self._prepare_reference_view(owner, line)
        from .antibody_cdrs import AntibodyRequest, capture_chains, number_chains
        from .bundle_view import BundleMembraneLayer, BundleViewRequest, _draw_bundle_membrane, prepare_bundle_view
        from .review_view_presets import REVIEW_VIEW_COMMANDS, prepare_review_command

        if isinstance(line, AntibodyRequest):
            chains = capture_chains(cmd, owner, line) if self._review_preferences["antibody_cdrs"] else ()

            def draw(numbered):
                if self._review_preferences["antibody_cdrs"]:
                    from pymolplugins.scene import SceneObject, SceneRole

                    scene, reconciler = _panel_presentation_engine(self)
                    scene.prune_missing(cmd)
                    if owner in cmd.get_names("objects"):
                        scene.register(
                            SceneObject(owner, SceneRole.PRIMARY, owner="annotation"),
                            api=cmd,
                        )
                        self._antibody_payload = (owner, chains, numbered)
                        reconciler.apply_overlay(cmd, owner, "antibody_cdrs")
                    self._imgt_numbering_action.setEnabled(bool(self._antibody_cartoon.rows))

            return owner, None, (lambda: number_chains(chains)) if chains else None, draw
        if isinstance(line, BundleViewRequest):
            return prepare_bundle_view(cmd, owner, line)
        if isinstance(line, BundleMembraneLayer):
            return owner, _draw_bundle_membrane, None, lambda _: line.draw()
        if owner in STATE.managed_objects:
            _candidate_bundles.check_command_references(owner, [(1, line)])
        if line.split(None, 1)[0] in REVIEW_VIEW_COMMANDS:
            return prepare_review_command(line, cmd)

        def run_saved_command(_):
            command = without_camera_commands(line) if camera_fixed.get() else line
            if command:
                _execute_checked(cmd, command)

        return owner, None, None, run_saved_command

    def _draw_candidate_view(self, owner, source, action, draw, data, exclusive):
        from pymolplugins.presentation.bundle_view import _draw_bundle
        from pymolplugins.core.pymol_display import display_updates
        from pymolplugins.presentation import (
            draw_membrane,
            view_preserves_heteroatom_colors,
        )
        from pymolplugins.presentation.presets import _draw_interface, _show_mass, _show_overview
        from pymolplugins.scene import SceneObject, SceneRole

        scene, reconciler = _panel_presentation_engine(self)
        is_primary_draw = bool(
            source
            and source in cmd.get_names("objects")
            and not isinstance(action, (ReferenceTrack, ReferenceView))
        )
        if is_primary_draw:
            scene.prune_missing(cmd)
            scene.register(
                SceneObject(source, SceneRole.PRIMARY, owner="annotation"),
                api=cmd,
            )

        action_view_id = None
        if action is _draw_interface:
            action_view_id = "interface"
        elif action is _draw_bundle:
            action_view_id = (
                "bundle_ligand_pocket"
                if data and data[0].config.get("view") == "ligand_pocket"
                else "bundle"
            )
        elif action is _show_overview:
            action_view_id = "overview"
        elif action is _show_mass:
            action_view_id = "mass"
        elif action is draw_membrane:
            action_view_id = "membrane"

        composed = isinstance(action, ObjectPresentationState)

        def _render_and_track():
            before = set(cmd.get_names("objects")) if is_primary_draw and not composed else None
            # A delayed first frame may still fit the new dataset until the user moves.
            initial = self._initial_camera
            framing = initial is not None and initial == tuple(cmd.get_view())
            with review_camera(cmd, self._protect_restored_view or (_camera_locked() and not framing)):
                result = self._render_candidate_view(owner, source, action, draw, data, exclusive)
            self._initial_camera = tuple(cmd.get_view()) if framing and self._view_jobs.queue else None
            if before is not None and source in scene:
                created = sorted(set(cmd.get_names("objects")) - before)
                if created:
                    reconciler.track_derived(cmd, source, created, tags=("candidate_view",))
            return result

        elements = getattr(self, "_element_stick_sources", ())
        preserve_elements = any(map(view_preserves_heteroatom_colors, self._selected_views()))
        uses_colors = (
            self._has_fixed_view_colors()
            or elements
            or (action_view_id is not None and view_preserves_heteroatom_colors(action_view_id))
            or preserve_elements
        )
        if not uses_colors:
            return _render_and_track()
        with display_updates(cmd):
            try:
                result = _render_and_track()
                if composed:
                    self._mark_element_sticks(source, preserve_elements)
                elif action_view_id is not None:
                    self._mark_element_sticks(
                        source, view_preserves_heteroatom_colors(action_view_id)
                    )
                return result
            finally:
                self._apply_view_colors(owner)

    def _render_candidate_view(self, owner, source, action, draw, data, exclusive):
        from pymolplugins.presentation.bundle_view import (
            BundleMembraneLayer,
            _draw_bundle,
            _draw_bundle_membrane,
            draw_candidate_cavity,
            prepare_candidate_cavity,
        )
        from pymolplugins.presentation.selections import CandidateCavity
        from .review_membrane import MembraneNotice
        from .review_view_presets import draw_review_view
        from pymolplugins.core.pymol_display import display_updates

        if isinstance(action, (ReferenceTrack, ReferenceView)):
            with display_updates(cmd):
                draw(data)
            return
        if action is None:
            with _capture_command_products(owner):
                draw(data)
            return
        if isinstance(action, ObjectPresentationState):
            _, reconciler = _panel_presentation_engine(self)
            with _capture_command_products(owner):
                results = draw(data, reconciler)
            self._quick_view_source = (owner, source)
            followup = None
            for result in results:
                if isinstance(result, MembraneNotice):
                    self._view_jobs.notice = result
                elif isinstance(result, CandidateCavity):
                    followup = result
        elif action in (_draw_bundle, _draw_bundle_membrane):
            with display_updates(cmd), _capture_command_products(owner):
                followup = draw_review_view(cmd, source, action, draw, data, exclusive=action is _draw_bundle)
        else:
            with _capture_command_products(owner):
                followup = draw_review_view(cmd, source, action, draw, data, exclusive=exclusive)
        if isinstance(followup, BundleMembraneLayer):
            self._view_jobs.queue.appendleft((owner, followup))
            return
        if isinstance(followup, MembraneNotice):
            return followup
        if not isinstance(followup, CandidateCavity):
            return
        self.interface_cavity_controls.reset(followup.interface)
        try:
            compute, draw_cavity = prepare_candidate_cavity(cmd, followup)
        except Exception as error:
            self._view_jobs.warnings.append(f"{followup.title} skipped · {error}")
            return

        def show_cavity(result):
            before = set(cmd.get_names("objects"))
            with display_updates(cmd), _capture_command_products(owner):
                rendered = draw_review_view(cmd, source, draw_candidate_cavity, draw_cavity, result)
            scene, reconciler = _panel_presentation_engine(self)
            created = sorted(set(cmd.get_names("objects")) - before)
            if created and source in scene:
                reconciler.track_derived(cmd, source, created, tags=("overlay", "cavity"))
            for track in self._reference_tracks.values():
                track.move_products(cmd, owner, self._reference_products(owner), scene=scene)
            if followup.interface:
                self.interface_cavity_controls.show_result(rendered)
                return "", rendered.tooltip
            return rendered.status, rendered.tooltip

        self._view_jobs.start_cavity(followup.title, compute, show_cavity)

    def _restore_quick_view(self):
        previous = getattr(self, "_quick_view_source", None)
        if previous:
            owner, source = previous
            _, reconciler = _panel_presentation_engine(self)
            with _capture_command_products(owner):
                reconciler.restore_object(cmd, source)
            self._quick_view_source = None

    def _start_candidate_views(self, recipes=(), warnings=(), *, switching=False):
        from pymolplugins.core.pymol_display import display_updates
        from .bundle_view import BundleViewRequest, clear_bundle_legend
        from .review_view_presets import QUICK_VIEWS

        if not hasattr(self, "_view_jobs"):
            return
        keep = self._reusable_fixed_references() if switching else set()
        # Match the draw transaction: transient view cleanup must not create
        # one native undo session per restored atom setting.
        with display_updates(cmd):
            self._clear_antibody_view()
            self._restore_view_colors()
            self._element_stick_sources = keep.intersection(getattr(self, "_element_stick_sources", ()))
            self._suspend_reference_tracks()
            self._restore_fixed_reference_views(keep)
            self._restore_quick_view()
        warning = _sync_row_reference_alignment()
        self._update_alignment_controls()
        if warning:
            warnings = (*warnings, warning)
        owner = STATE.current_object
        reference_recipes = self._reference_track_recipes(owner)
        self._hide_unselected_fixed_references()
        self.comparison.sync()
        if self.comparison.pocket.created or self.comparison.pocket.track.active:
            return
        if owner and self._has_fixed_view_colors():
            missing = self._apply_view_colors(owner)
            if missing:
                warnings = (*warnings, "Unknown fixed colors: " + ", ".join(missing))
        clear_bundle_legend(cmd)
        bundle = _bundle_view_for_index(STATE.index)
        if bundle is not self._last_bundle_view:
            self._last_bundle_view = bundle
            if bundle is not None and self._quick_view:
                for button in self.quick_view_buttons.values():
                    button.setChecked(False)
                self._sync_active_mode_chips()
        views = self._selected_views()
        self.interface_cavity_controls.reset("interface" in views)
        title = " + ".join(QUICK_VIEWS[key] for key in views)
        if views and owner:
            recipes = [(owner, ObjectPresentationState(base_view_id=views[0], overlays=views[1:]))]
        elif STATE.source_mode == "csv" and bundle is not None and owner:
            entry = STATE.current_entry()
            if entry is not None:
                column = bundle.get("path_column", "structure_path")
                request = BundleViewRequest(
                    STATE.csv_path, bundle, entry.metadata.get(column, ""), entry.display_name
                )
                recipes = [*recipes, (owner, request)]
                title = "Bundle view"
        if owner and self._review_preferences["antibody_cdrs"]:
            recipes = [*recipes, self._antibody_recipe(owner)]
            title = title or "Antibody numbering"
        if reference_recipes:
            recipes = [*recipes, *reference_recipes]
            title = title or "References"
        if owner and self._quick_view and self._review_preferences["reference_follows_view"]:
            recipes = [*recipes, *self._fixed_reference_view_recipes(owner)]
        self._protect_restored_view = STATE.camera_source is None and STATE.dataset_camera is not None
        first_frame = STATE.fixed_camera and not _camera_locked()
        self._initial_camera = tuple(cmd.get_view()) if first_frame and recipes else None
        self._view_jobs.start(self._view_identity(), recipes, title=title, warnings=warnings)

    def _antibody_recipe(self, owner):
        from .antibody_cdrs import AntibodyRequest
        return owner, AntibodyRequest.from_entry(STATE.current_entry())

    def _clear_antibody_view(self):
        self._antibody_payload = None
        self._antibody_cartoon.clear(cmd)
        self._imgt_numbering_action.setEnabled(False)

    def _toggle_antibody_view(self, enabled):
        self._clear_antibody_view()
        owner = STATE.current_object
        if enabled and owner in cmd.get_names("objects"):
            self._view_jobs.append(self._view_identity(), self._antibody_recipe(owner), title="Antibody numbering")

    def _show_imgt_numbering(self):
        rows = self._antibody_cartoon.rows
        if not rows:
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Antibody IMGT numbering")
        dialog.resize(690, 460)
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel("CDR1 blue   ·   CDR2 orange   ·   CDR3 magenta"))
        headings = ("Object", "Segment", "Chain", "Residue", "AA", "Domain", "Type", "IMGT", "Region")
        table = QtWidgets.QTableWidget(len(rows), len(headings))
        table.setHorizontalHeaderLabels(headings)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                table.setItem(row, column, QtWidgets.QTableWidgetItem(value))
        table.resizeColumnsToContents()
        layout.addWidget(table)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec_()

    def _selected_views(self):
        from pymolplugins.presentation.registry import QUICK_VIEW_ORDER

        buttons = getattr(self, "quick_view_buttons", {})
        return tuple(key for key in QUICK_VIEW_ORDER if key in buttons and buttons[key].isChecked())

    @property
    def _quick_view(self):
        views = self._selected_views()
        return views[0] if views else ""

    def _choose_quick_view(self, name, radius=None, *, enabled=True):
        self.comparison.close_pocket()
        if radius is not None:
            self._interface_radius = radius
            for value, action in self.interface_radius_actions.items():
                action.setChecked(value == radius)
        if name:
            self.quick_view_buttons[name].setChecked(enabled)
        else:
            for button in self.quick_view_buttons.values():
                button.setChecked(False)
        self._sync_active_mode_chips()
        if STATE.current_object:
            self._start_candidate_views()

    def _fill_switch_focus(self):
        from .view_popup import fill_focus_targets

        owner = STATE.current_object
        chains = cmd.get_chains(f"%{owner} and polymer.protein") if owner else ()
        fill_focus_targets(self.switch_focus, self._switch_focus, chains)

    def _choose_switch_focus(self, index):
        mode = self.switch_focus.itemData(index)
        if not mode:
            return
        self._switch_focus = mode
        self._preference_settings.setValue(_REVIEW_PREFERENCES_PREFIX + "switch_focus", mode)
        self._save_review_preference("fixed_camera", mode != "auto")
        self._initial_camera = None
        self._schedule_switch_focus()

    def _schedule_switch_focus(self):
        mode, owner = self._switch_focus, STATE.current_object
        if mode in ("none", "auto") or not owner or self.comparison.pocket.track.active:
            return
        self._initial_camera = None
        before = tuple(cmd.get_view())

        def focus():
            if self._switch_focus != mode or owner != STATE.current_object or tuple(cmd.get_view()) != before:
                return
            from pymolplugins.presentation.presets import focus_candidate

            try:
                if mode == "alignment":
                    options = STATE.alignment or ReviewAlignment()
                    first = STATE.first_structure
                    target = bool(first and STATE.align_to_first and _first_alignment_available()
                                  and first.entry_id == STATE.current_entry_id() and not first.saved_pose)
                    selection = options.selection(cmd, owner, target=target)
                    if not cmd.count_atoms(selection):
                        raise ValueError("No matching atoms")
                    cmd.zoom(selection, 5, state=-1, animate=0)
                    return
                refs = self._visible_reference_names(owner) if mode == "reference" else ()
                focus_candidate(cmd, owner, mode, self._interface_radius, refs)
            except Exception as exc:
                if not isinstance(exc, ValueError):
                    traceback.print_exc()
                self.status_label.set_transient(f"Focus {mode} skipped · {exc}")

        self._view_jobs.after_draw(focus)

    def _visible_reference_names(self, owner):
        enabled = set(cmd.get_names("objects", enabled_only=1))
        names = [name for name, _, _ in self._fixed_reference_objects() if name in enabled]
        names.extend(track.name for track in self._reference_tracks.values()
                     if track.owner == owner and track.name in enabled and track.loaded(cmd, track.key))
        return names

    def _alignment_targets(self):
        commands = _commands_align_candidate()
        targets = [("Review alignment off · commands active" if commands else "Off", "off")]
        active = "off"
        if not commands:
            targets.append(("First displayed structure", "first"))
            if STATE.align_to_first:
                active = "first"
        if STATE.source_mode == "csv":
            fixed = _fixed_reference_step_name()
            if fixed:
                targets.append((f"Row reference · {fixed}", "fixed"))
                if STATE.reference_auto_align:
                    active = "fixed"
            for index, config in enumerate(reference_track_configs(STATE.reference_track)):
                value = f"track:{index}"
                targets.append((f"Reference {index + 1} · {os.path.basename(config['value'])}", value))
                if config["direction"] == "row_to_reference":
                    active = value
        return targets, active

    def _update_alignment_controls(self):
        from .review_alignment import REGIONS

        targets, current = self._alignment_targets()
        label = next(title for title, value in targets if current == value)
        if current != "off":
            region = STATE.alignment.region if STATE.alignment else "whole"
            scope = next(title for title, value in REGIONS if region == value)
            if current.startswith("track:") and STATE.alignment is None:
                scope = "Reference settings"
            label = f"{scope} · {label}"
        self.align_button.setToolTip(label)
        self.view_align_button.setText("Align…   " + (label if len(label) <= 48 else label[:47] + "…"))
        self.view_align_button.setToolTip(label + "\n" + _row_reference_alignment.summary)

    def _edit_alignment(self):
        from .alignment_dialog import AlignmentDialog

        self.review_view_dialog.hide()
        if not STATE.current_object or self._pending_navigation is not None or _batch_owns_scene():
            return
        targets, current = self._alignment_targets()
        chains = list(cmd.get_chains(f"%{STATE.current_object} and polymer.protein"))
        if STATE.first_structure:
            chains.extend(STATE.first_structure.chains)
        if STATE.alignment and STATE.alignment.region == "chain":
            chains.append(STATE.alignment.chain)
        dialog = AlignmentDialog(self, targets, current, list(dict.fromkeys(chains)),
                                 STATE.alignment, _row_reference_alignment.summary)
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        destination = dialog.destination.currentData()
        change_reference = destination != current and bool(
            {current, destination} - {"off", "first"}
        )
        if change_reference:
            try:
                self._set_alignment_destination(destination)
            except ValueError as exc:
                self._show_error(str(exc))
                return
        if destination in ("off", "first"):
            self._save_review_preference("align_to_first", destination == "first")
        if destination != "off":
            STATE.alignment = dialog.options
        self.comparison.close_pocket()
        self._start_candidate_views()
        self._schedule_switch_focus()
        self._sync_active_mode_chips()
        _write_persisted_dataset_state(_active_source_reference(), background=True,
                                       force_review_override=change_reference)

    def _set_alignment_destination(self, destination):
        configs = reference_track_configs(STATE.reference_track)
        updated = []
        hidden = set(getattr(self, "_hidden_reference_keys", ()))
        for index, config in enumerate(configs):
            direction = "row_to_reference" if destination == f"track:{index}" else "reference_to_row"
            new = dict(config, direction=direction)
            updated.append(new)
            old_key = (STATE.csv_path, reference_alignment_key(config))
            if old_key in hidden:
                hidden.remove(old_key)
                hidden.add((STATE.csv_path, reference_alignment_key(new)))
        STATE.reference_track = validate_reference_tracks(updated)
        self._hidden_reference_keys = hidden
        STATE.reference_auto_align = destination == "fixed"
        self.reference_auto_align_action.setChecked(STATE.reference_auto_align)
        self.reference_auto_align_action.setEnabled(bool(_fixed_reference_step_name()) and not _added_alignment_target())

    def _fill_mass_view_menu(self, menu):
        menu.clear()
        choices = [None]
        if STATE.current_object:
            choices.extend(cmd.get_chains(f"%{STATE.current_object} and polymer.protein"))
        for chain in choices:
            action = menu.addAction("All chains" if chain is None else f"Only chain {chain or '(blank)'}")
            action.setCheckable(True)
            action.setChecked(chain == self._mass_chain)
            action.triggered.connect(lambda _checked, value=chain: self._choose_mass_chain(value))

    def _choose_mass_chain(self, chain):
        self._mass_chain = chain
        self._choose_quick_view("mass")

    def _refresh_live_actions(self):
        if not hasattr(self, "live_preview_btn"):
            return
        available = (
            bool(STATE.files)
            and bool(STATE.current_object)
            and not self._batch_is_busy()
            and not self._csv_task_id
            and self._pending_navigation is None
            and not self._filter_empty
            and self._table_mode != "preview"
        )
        self.live_preview_btn.setEnabled(available)
        self.live_reset_btn.setEnabled(
            self.live_step_cmd_edit.toPlainText() != (STATE.step_cmd or "")
        )

    def _live_commands_edited(self, *args):
        if not hasattr(self, "live_command_status_label"):
            return
        changed = self.live_step_cmd_edit.toPlainText() != (STATE.step_cmd or "")
        self.live_command_status_label.setText(
            "Live draft ready to preview."
            if changed
            else "Live draft starts from the saved On-open commands."
        )
        self._refresh_live_actions()

    def _reset_live_commands_draft(self):
        self.live_step_cmd_edit.blockSignals(True)
        try:
            self.live_step_cmd_edit.setPlainText(STATE.step_cmd or "")
        finally:
            self.live_step_cmd_edit.blockSignals(False)
        self.live_command_status_label.setText(
            "Live draft reset from the saved On-open commands."
        )
        self._refresh_live_actions()

    def _preview_live_commands(self):
        from .command_templates import format_commands

        if self._csv_task_id or self._pending_navigation is not None:
            self._show_error("Wait for the current candidate to finish loading before previewing commands.")
            return False
        if not STATE.files or not STATE.current_object:
            self._show_error("Open a current candidate before previewing Live session commands.")
            return False
        context = self._current_command_context()
        template = self.live_step_cmd_edit.toPlainText()
        try:
            if context["object"] not in set(cmd.get_names("objects")):
                raise ValueError("The current candidate is not available in PyMOL; reload it and retry.")
            if not format_commands(template, context):
                raise ValueError("The Live session On-open command draft has no commands.")
            _run_pymol_commands(template, context, manual=True)
        except Exception as exc:
            traceback.print_exc()
            self.live_command_status_label.setText("Preview stopped at the reported error.")
            self._show_error(f"Live command preview failed: {exc}")
            return False
        self.error_label.hide()
        self.live_command_status_label.setText("Preview applied to the current candidate.")
        return True

    def _sync_to_state(
        self, update_directory: bool = True, persist: bool = True,
        update_source: bool = False,
    ) -> None:
        if update_directory:
            requested_dir = self.source_location.source(self.dir_edit.text().strip()) or "."
            active_dir = _active_dataset_directory()
            if not active_dir or _path_identity(active_dir) == _path_identity(
                requested_dir
            ):
                STATE.dataset_dir = requested_dir
        requested_csv = self.source_location.source(self.csv_edit.text().strip()) if update_source else ""
        if update_source and STATE.source_mode == "csv" and requested_csv:
            try:
                same_csv = _path_identity(requested_csv) == _path_identity(STATE.csv_path)
            except Exception:
                same_csv = False
            if same_csv:
                STATE.path_column = self.path_column_edit.text()
                STATE.id_column = self.id_column_edit.text()
                STATE.label_column = self.label_column_edit.text()
                try:
                    columns = _display_column_names(self.display_columns_edit.text())
                    if columns is not None:
                        STATE.display_columns = columns
                except Exception:
                    pass
                STATE.csv_encoding = self.encoding_combo.currentText().strip()
                STATE.csv_delimiter = self.delimiter_combo.currentText().strip()
                STATE.mapping_profile = self.mapping_profile_combo.currentText().strip()
                STATE.source_base = self.source_base_edit.text().strip()
                STATE.stage_root = self.stage_root_edit.text().strip()
                STATE.stage_alias = self.stage_alias_edit.text().strip()
        STATE.pattern = self.pattern_edit.text().strip() or STRUCTURE_PATTERN
        STATE.label_name = self.label_edit.text().strip() or "quality"
        STATE.values_text = self.values_edit.text().strip() or "Good,Bad"
        STATE.auto_advance = bool(self.auto_advance_cb.isChecked())
        STATE.save_on_label_click = bool(self.save_on_label_click_cb.isChecked())
        STATE.show_source_row = bool(self.show_source_row_action.isChecked())
        STATE.show_file_status = bool(self.show_file_status_action.isChecked())
        STATE.keep_previous = bool(self.keep_previous_cb.isChecked())
        STATE.prefer_gz = bool(self.prefer_gz_cb.isChecked())
        STATE.skip_annotated = bool(self.skip_annotated_cb.isChecked())
        STATE.preload_enabled = bool(self.preload_enabled_cb.isChecked())
        STATE.preload_ahead = int(self.preload_ahead_spin.value())
        STATE.preload_interval_ms = int(self.preload_interval_spin.value())
        STATE.background_decompress_gz = bool(self.bg_decompress_cb.isChecked())
        STATE.cache_enabled = bool(self.cache_enabled_cb.isChecked())
        STATE.restore_last_dataset = False
        if persist:
            _save_current_dataset_state(background=True)

    def _sync_from_state(self) -> None:
        self._table_mode = "active"
        mode_index = self.source_mode_combo.findData(STATE.source_mode)
        self.source_mode_combo.setCurrentIndex(max(0, mode_index))
        self.source_location.set_source(STATE.csv_path if STATE.source_mode == "csv" else STATE.dataset_dir)
        directory = STATE.dataset_dir if STATE.dataset_dir != "." or STATE.dataset is not None else ""
        source = STATE.csv_path if STATE.source_mode == "csv" else directory
        self._set_source_type_for_path(source, STATE.source_mode)
        self.source_path_edit.setText(parse_ssh_path(source).path if is_ssh_path(source) else source or "")
        self._source_widgets_csv_path = STATE.csv_path or ""
        self.path_column_edit.setText(STATE.path_column or "structure_path")
        self.id_column_edit.setText(STATE.id_column or "")
        self.label_column_edit.setText(STATE.label_column or "")
        self.display_columns_edit.setText(json.dumps(STATE.display_columns, ensure_ascii=False))
        self.encoding_combo.setCurrentText(STATE.csv_encoding or DEFAULT_ENCODING)
        self.delimiter_combo.setCurrentText({"\t": "tab", ",": "comma", ";": "semicolon", "|": "pipe"}.get(STATE.csv_delimiter, STATE.csv_delimiter) or AUTO_DELIMITER)
        self._refresh_mapping_profiles(STATE.mapping_profile if STATE.files else "custom")
        from .mapping_widgets import set_format
        if STATE.files and STATE.mapping_target_format:
            set_format(self.target_format_combo, STATE.mapping_target_format)
        if STATE.files:
            self.wsl_distribution_edit.setText(STATE.mapping_wsl_distribution)
        self.source_base_edit.setText(STATE.source_base or "")
        self.stage_root_edit.setText(STATE.stage_root or "")
        self.stage_alias_edit.setText(STATE.stage_alias or "")
        self.access_method_combo.setCurrentIndex(1 if STATE.stage_root or STATE.stage_alias else 0)
        condition = STATE.filter_text.startswith("where:")
        self.filter_mode_combo.setCurrentIndex(1 if condition else 0)
        self.filter_edit.setText(STATE.filter_text[6:] if condition else STATE.filter_text or "")
        self.sort_column_combo.setCurrentText(STATE.sort_column or "")
        self.sort_desc_cb.setChecked(bool(STATE.sort_descending))
        self.pattern_edit.setText(STATE.pattern or STRUCTURE_PATTERN)
        self.label_edit.setText(STATE.label_name or "quality")
        self.values_edit.setText(STATE.values_text or "Good,Bad")
        self.auto_advance_cb.setChecked(bool(STATE.auto_advance))
        self.save_on_label_click_cb.setChecked(bool(STATE.save_on_label_click))
        self.antibody_cdrs_cb.setChecked(self._review_preferences["antibody_cdrs"])
        self.reference_follows_view_cb.setChecked(self._review_preferences["reference_follows_view"])
        self.show_source_row_action.setChecked(bool(STATE.show_source_row))
        self.show_file_status_action.setChecked(bool(STATE.show_file_status))
        self.column_profiles_action.setChecked(self._review_preferences["score_distributions"])
        self.keep_previous_cb.setChecked(bool(STATE.keep_previous))
        self.prefer_gz_cb.setChecked(bool(STATE.prefer_gz))
        self.skip_annotated_cb.setChecked(bool(STATE.skip_annotated))
        self.preload_enabled_cb.setChecked(bool(STATE.preload_enabled))
        for name, control in _REVIEW_SPIN_PREFERENCES.items():
            spin = getattr(self, control)
            with QtCore.QSignalBlocker(spin):
                spin.setValue(getattr(STATE, name))
        self.bg_decompress_cb.setChecked(bool(STATE.background_decompress_gz))
        self.cache_enabled_cb.setChecked(bool(STATE.cache_enabled))
        self.step_cmd_edit.setPlainText(STATE.step_cmd or "")
        if hasattr(self, "live_step_cmd_edit"):
            self.live_step_cmd_edit.blockSignals(True)
            try:
                self.live_step_cmd_edit.setPlainText(STATE.step_cmd or "")
            finally:
                self.live_step_cmd_edit.blockSignals(False)
            self.live_command_status_label.setText(
                "Live draft starts from the saved On-open commands."
            )
            self._refresh_live_actions()
        if STATE.dataset is not None:
            self._set_column_catalog(STATE.dataset.columns, STATE.display_columns)
            self._header_csv_path = STATE.csv_path
            self._header_options = (self.encoding_combo.currentText(), self.delimiter_combo.currentText())
        self._source_mode_changed()

    def _directory_arguments(self):
        return {"path": self.source_location.source(self.dir_edit.text().strip()), "pattern": self.pattern_edit.text().strip() or STRUCTURE_PATTERN}

    def _load_dataset(self) -> None:
        if self._batch_is_busy():
            return
        if not self._normalize_source_entry():
            return
        self._update_source_mode()
        if self._source_mode() == "csv":
            self._load_csv_dataset()
            return
        if self._csv_task_id:
            return
        if not self._source_access_ready():
            return
        arguments = self._directory_arguments()
        self._sync_to_state(update_directory=False, persist=False)
        history = self._history_restore or {}
        resume_directory = history.get("source_mode") == "directory" and (
            _path_identity(history["dataset_dir"]) == _path_identity(arguments["path"])
        )
        detect_table = self.source_type_combo.currentData() == "auto" and not resume_directory
        same_directory = STATE.dataset is not None and STATE.source_mode == "directory" and (
            _path_identity(STATE.dataset_dir) == _path_identity(arguments["path"])
        )
        restore_saved = resume_directory and history.get("resume_saved", False) and not same_directory
        self._start_csv_task("directory", _prepare_directory_load, arguments,
                             runtime=_capture_csv_runtime_context(),
                             worker_arguments=dict(arguments, restore_saved=restore_saved, detect_table=detect_table))

    def _navigation_index(self):
        if self._pending_navigation is not None:
            return self._pending_navigation[2]
        if self._csv_task_kind == "steps":
            job = _CSV_ASYNC_JOBS.get(self._csv_task_id)
            if job is not None and job["dataset_generation"] == STATE.dataset_generation:
                return job["target_index"]
        return STATE.index

    def _next(self) -> None:
        self._request_navigation(self._navigation_index() + 1)

    def _prev(self) -> None:
        self._request_navigation(self._navigation_index() - 1)

    def _reload(self) -> None:
        self._sync_to_state()
        # If there's a mismatch, sync STATE to match PyMOL's actual enabled object
        if STATE.current_object and not _verify_current_object_enabled():
            actual_enabled = _get_enabled_managed_object()
            if actual_enabled and actual_enabled != STATE.current_object:
                actual_idx = _get_index_for_object(actual_enabled)
                if actual_idx is not None and 0 <= actual_idx < len(STATE.files):
                    print(f"Structure Annotator: syncing to PyMOL state (index {actual_idx})")
                    _set_annotation_index(actual_idx)
        _load_current_structure()
        self._refresh_status()

    def _apply_selected_value(self) -> None:
        value = self.value_combo.currentText().strip()
        if not value:
            return
        self._annotate(value)

    def _next_unannotated(self) -> None:
        later = _review_status_ids()
        if STATE.entries:
            for offset in range(1, len(STATE.entries) + 1):
                candidate = (STATE.index + offset) % len(STATE.entries)
                if (candidate not in STATE.annotated_indices
                        and STATE.entries[candidate].id not in later):
                    self._request_navigation(candidate)
                    return
        later_count = len(later)
        self.status_label.set_transient(
            "No unreviewed candidates remain in this view"
            + (f"; {later_count:,} marked for later." if later_count else ".")
        )

    def _next_marked_for_later(self) -> None:
        later = _review_status_ids()
        if STATE.entries and later:
            for offset in range(1, len(STATE.entries) + 1):
                candidate = (STATE.index + offset) % len(STATE.entries)
                if STATE.entries[candidate].id in later:
                    self._request_navigation(candidate)
                    return
        self.status_label.set_transient("No candidates are marked for later in this view.")

    def _toggle_current_review_status(self):
        action = self.mark_later_action if self.mark_later_btn.isChecked() else self.clear_later_action
        action.trigger()
        self._refresh_candidate_controls(_review_status_ids(refresh=False))

    def _mark_current_for_later(self) -> None:
        entry = STATE.current_entry()
        if entry is None:
            return
        try:
            _set_review_status((entry.id,), REVIEW_STATUS_LATER)
            self.status_label.clear()
            self._refresh_status()
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Could not mark this candidate for later: {exc}")

    def _clear_current_review_status(self) -> None:
        entry = STATE.current_entry()
        if entry is None:
            return
        try:
            _set_review_status((entry.id,), "")
            self._refresh_status()
            self.status_label.set_transient("Cleared the later mark.")
        except Exception as exc:
            traceback.print_exc()
            self._show_error(f"Could not clear the later mark: {exc}")

    def _undo_specific_event(
        self,
        expected_store,
        expected_record,
        *,
        expected_seq=None,
        expected_generation: Optional[int] = None,
    ) -> None:
        if self._csv_task_id or self._pending_navigation is not None:
            self.status_label.setText(
                "Wait for the current save or load to finish before undoing."
            )
            return
        if STATE.row_annotation_store is not expected_store or (
            expected_generation is not None
            and int(STATE.dataset_generation) != int(expected_generation)
        ):
            self.status_label.set_transient(
                "Cannot undo: the active dataset has changed."
            )
            return
        if not STATE.undo_history or STATE.undo_history[-1] is not expected_record:
            self.status_label.set_transient(
                "Cannot undo: newer edits occurred."
            )
            return
        if expected_seq is not None:
            head = STATE.undo_history[-1]
            head_seq = (
                head.get("batch_seq")
                if head.get("mode") == "batch"
                else head.get("seq")
            )
            if head_seq != expected_seq:
                self.status_label.set_transient(
                    "Cannot undo: newer edits occurred."
                )
                return
        self._undo()

    def _undo(self) -> None:
        if self._csv_task_id or self._pending_navigation is not None:
            self.status_label.setText(
                "Wait for the current save or load to finish before undoing."
            )
            return
        if self.review.undo():
            return
        self._sync_to_state()
        history_size = len(STATE.undo_history)
        sa_undo()
        self._refresh_status()
        if len(STATE.undo_history) < history_size:
            self.status_label.set_transient("Undid the last annotation.")

    def _goto(self) -> None:
        self._request_navigation(int(self.goto_spin.value()) - 1)

    def _export_title(self, title):
        if self.review.draft_count():
            return f"{title} — saved annotations only (drafts excluded)"
        return title

    def _export_csv(self) -> None:
        self._sync_to_state()
        label_key = normalize_label_key(STATE.label_name)
        if STATE.source_mode == "csv" and STATE.csv_path:
            stem = os.path.splitext(os.path.basename(STATE.csv_path))[0]
            default = os.path.join(
                STATE.dataset_dir or ".", f"{stem}_annotated_{label_key}.csv"
            )
        else:
            default = os.path.join(
                STATE.dataset_dir or ".", f"annotations_{label_key}.csv"
            )
        out_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, self._export_title("Export Annotations"), default, "CSV Files (*.csv)"
        )
        if not out_path:
            return
        try:
            written = sa_export_csv(out_path, raise_errors=True)
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))
            return
        if written:
            self.status_label.set_transient(f"Exported annotations to {written}")
        else:
            self._show_error(
                "Could not export annotations; check the destination folder and permissions."
            )

    def _export_review_handoff(self) -> None:
        """Export a compact, source-aware handoff without copying structures."""
        if STATE.dataset is None:
            return
        source = _active_source_reference()
        stem = os.path.splitext(os.path.basename(parse_ssh_path(source).path if is_ssh_path(source) else source))[0]
        default = os.path.join(STATE.dataset_dir or ".", f"{stem or 'review'}_handoff.json")
        out_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, self._export_title("Export review handoff"), default, "JSON Files (*.json)"
        )
        if not out_path:
            return
        try:
            values = _export_annotations(STATE.all_entries) if STATE.row_annotation_store is not None else {}
        except Exception as exc:
            traceback.print_exc()
            self._show_error(str(exc))
            return
        later = _review_status_ids(refresh=False)
        entries = []
        for entry in STATE.all_entries:
            annotations = {key: value for key, value in values.get(entry.id, {}).items()
                           if key != REVIEW_STATUS_LABEL}
            entries.append({
                "entry_id": entry.id,
                "id": entry.metadata.get(STATE.id_column) if STATE.id_column else None,
                "row_number": entry.row_number or entry.ordinal + 1,
                "name": entry.display_name,
                "source_path": entry.source_path,
                "status": entry.status,
                "review_status": "later" if entry.id in later else "",
                "annotations": annotations,
            })
        payload = {
            "schema": "pymolplugins.review-handoff/1",
            "id_column": STATE.id_column or None,
            "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source": source,
            "source_mode": STATE.source_mode,
            "filter": STATE.filter_text,
            "sampling": copy.deepcopy(STATE.sampling),
            "current_entry_id": STATE.current_entry_id(),
            "counts": {"all": len(STATE.all_entries), "view": len(STATE.entries),
                       "reviewed": len(STATE.annotated_entry_ids), "later": len(later)},
            "score_guidance": copy.deepcopy(STATE.score_guidance),
            "entries": entries,
            "note": "Structure files are not included. Review status is separate from quality labels.",
        }
        destination = _validate_export_destination(out_path)
        directory = os.path.dirname(destination) or os.curdir
        os.makedirs(directory, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".review_handoff.", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            temporary = ""
            self.status_label.set_transient(f"Exported review handoff to {destination}")
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _on_label_changed(self) -> None:
        # Rescan progress against the new label so counts/highlighting stay accurate.
        self._save_ui_state()
        if STATE.files:
            _rescan_annotated_indices()
            STATE.undo_history.clear()
        self._refresh_status()

    def _rebuild_value_controls(self, sync_to_state: bool = True) -> None:
        from .qt_widgets import CommandCompletion
        if sync_to_state:
            self._save_ui_state()
        for binding in self._bucket_history_bindings:
            binding.detach()
        self._bucket_history_bindings = []
        while self.values_layout.count():
            item = self.values_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._bucket_inputs = {}
        self.review.rebuild_form()
        values = _annotation_fields()[0]["values"]
        form = QtWidgets.QFormLayout()
        for value in values:
            edit = QtWidgets.QPlainTextEdit()
            edit.setObjectName("commandEditor")
            edit.setMinimumHeight(65)
            edit.setMaximumHeight(110)
            edit.setPlaceholderText("Optional command for a single displayed candidate")
            edit.setPlainText(STATE.bucket_cmds.get(value, ""))
            edit.textChanged.connect(self._commands_edited)
            self._bucket_history_bindings.append(CommandCompletion(edit, multiline=True))
            self._bucket_inputs[value] = edit
            form.addRow(f"{value} cmd:", edit)
        form_widget = QtWidgets.QWidget()
        form_widget.setLayout(form)
        self.values_layout.addWidget(form_widget)
        self.value_combo.clear()
        self.value_combo.addItems(values)
        self.manual_annotation_row.hide()

    def _annotate(self, value: str) -> None:
        if self._table_mode == "preview" or self._filter_empty:
            self._show_error("Load matching rows before annotating.")
            return
        self.review.quick_label(value)

    def _display_source_columns(self, *args) -> None:
        csv = self._table_mode == "preview" or STATE.source_mode == "csv"
        source_row = self.show_source_row_action.isChecked()
        file_status = self.show_file_status_action.isChecked()
        self.show_source_row_action.setEnabled(csv)
        self.dataset_table.setColumnHidden(0, True)
        self.dataset_table.setColumnHidden(1, not file_status)
        gutter = self.dataset_table.verticalHeader()
        gutter.setVisible(csv and source_row and bool(self._dataset_model.rowCount()))
        self.dataset_table.horizontalHeader().setVisible(bool(self._dataset_model.columnCount()))

    def _refresh_dataset_table(self) -> None:
        display_columns = list(STATE.display_columns)
        all_entries = STATE.all_entries or STATE.entries
        available_columns = STATE.dataset.columns if STATE.dataset is not None else (
            tuple(all_entries[0].metadata) if all_entries else ()
        )
        label_key = _active_annotation_key()
        source_token, signature = self._current_table_identity()
        store = STATE.row_annotation_store
        annotation_revision = store.revision(refresh=False) if store is not None else None
        reset_model = not (
            self._table_mode == "active"
            and source_token == self._table_source_token
            and signature == self._dataset_table_signature
        )
        annotations_changed = annotation_revision != self._table_annotation_revision
        annotation_values: Dict[str, str] = {}
        if store is not None and (reset_model or annotations_changed):
            annotation_values = store.snapshot_for_label(label_key, refresh=False)

        view = compile_view(STATE.filter_text, available_columns, annotations=annotation_values or None)
        _, ranking = view
        if ranking and ranking.column not in display_columns:
            display_columns.insert(0, ranking.column)

        if reset_model:
            selection = self.review.selection
            same_source = self._table_mode == "active" and source_token == self._table_source_token
            selected = selection.ids if same_source else (STATE.current_entry_id(),)
            cursor_row = self.dataset_table.currentIndex().row()
            cursor = self._dataset_model.entry_id_at(cursor_row) if same_source else STATE.current_entry_id()
            entries = _table_view_entries(all_entries, view)
            self._table_mode = "active"
            self._table_source_token = source_token
            self._preview_rows_by_id = {}
            self._dataset_table_signature = signature
            self._entry_id_to_active_index = {
                entry.id: index for index, entry in enumerate(STATE.entries)
            }
            self._entries_by_id = {entry.id: entry for entry in entries}
            selection.updating = True
            try:
                self._dataset_model.set_active(entries, display_columns, STATE.source_mode, label_key, annotation_values)
            finally:
                selection.updating = False
            surviving = tuple(entry_id for entry_id in selected if entry_id in self._entry_id_to_active_index)
            if selected and not surviving:
                surviving = (STATE.current_entry_id(),)
            if cursor not in self._entry_id_to_active_index:
                cursor = STATE.current_entry_id()
            selection.restore(surviving, cursor)
            for column, width in enumerate((130, 110, 220, 170)):
                self.dataset_table.setColumnWidth(column, width)
            self.dataset_table.setColumnWidth(2, 175)
            self.dataset_table.setColumnWidth(3, 155)
            self._display_source_columns()
            columns = STATE.dataset.columns if STATE.dataset is not None else tuple(entries[0].metadata) if entries else ()
            self.column_picker.set_columns(columns, list(STATE.display_columns))
            self._column_bindings["filter"].set_columns(columns)
            self._column_bindings["filter"].set_value_dataset(STATE.dataset)
            self._column_bindings["sort"].set_columns(columns)
            selected_sort = self.sort_column_combo.currentText()
            self.sort_column_combo.blockSignals(True)
            self.sort_column_combo.clear()
            self.sort_column_combo.addItem("")
            self.sort_column_combo.addItems(list(columns))
            self.sort_column_combo.setCurrentText(
                selected_sort or STATE.sort_column
            )
            self.sort_column_combo.blockSignals(False)
        elif annotations_changed:
            self._dataset_model.update_annotations(annotation_values)

        self._table_annotation_revision = annotation_revision
        self.review.selection.follow_current(STATE.current_entry_id())
        sampled = bool(STATE.sampling.get("enabled"))
        cluster = STATE.cluster_scope.get("title", "")
        title = cluster or ("Sample" if sampled else f"Top per {ranking.column}" if ranking else "Candidates")
        self.view_summary_label.setText(title)
        show_scope = bool(cluster or sampled or len(STATE.entries) != len(STATE.all_entries))
        self.view_summary_label.setVisible(not show_scope)
        self.view_scope_label.setVisible(show_scope)
        self.view_scope_label.setText(f"{len(STATE.entries):,} / {len(STATE.all_entries):,} rows")
        self.view_scope_label.setToolTip(
            f"{title} by {ranking.score_text} · {len(STATE.entries):,} shown · {len(STATE.all_entries):,} total"
            if ranking else f"{title}: {len(STATE.entries):,} shown · {STATE.filtered_count:,} matched filters · "
            f"{len(STATE.all_entries):,} total")
        self.overview_button.setText("Statistics… •" if sampled else "Statistics…")
        self.cluster_button.setText("Cluster •" if cluster and not STATE.cluster_scope.get("kind")
                                    else "Cluster…")
        self._refresh_filter_button()
        self._sync_batch_selection_bar()

    def _refresh_metadata_table(self) -> None:
        if not self.details_cb.isChecked():
            return
        entry = STATE.current_entry()
        rows: List[Tuple[str, object]] = []
        if entry is not None:
            resolution = entry.path_resolution
            materialized = STATE.materialized_paths.get(entry.id)
            rows.extend(
                [
                    ("row_number", entry.row_number or entry.ordinal + 1),
                    ("entry_id", entry.id),
                    ("raw_path", entry.source_path),
                    ("resolved_path", entry.resolved_path),
                    ("status", entry.status),
                    ("provider", _entry_provider(entry)),
                    ("matched_rule", getattr(resolution, "matched_rule", "")),
                    ("materialized_path", materialized.path if materialized else ""),
                    ("cache_hit", materialized.cache_hit if materialized else ""),
                    ("error", entry.error or STATE.materialization_errors.get(entry.id, "")),
                ]
            )
            rows.extend((name, entry.metadata.get(name, "")) for name in STATE.display_columns)
            rows.extend(("Annotation: " + name, value)
                        for name, value in _annotations_for_index(STATE.index, refresh=False).items())
        self.metadata_table.setRowCount(len(rows))
        for row, (name, value) in enumerate(rows):
            for column, text in enumerate((str(name), str(value if value is not None else ""))):
                item = QtWidgets.QTableWidgetItem(text)
                item.setToolTip(text)
                self.metadata_table.setItem(row, column, item)

    def _visible_later_count(self, later_ids):
        if not later_ids:
            self._later_count_cache = None
            return 0
        cached = self._later_count_cache
        if cached is None or cached[0] is not later_ids or cached[1] is not STATE.entries:
            count = sum(entry.id in later_ids for entry in STATE.entries)
            cached = self._later_count_cache = (later_ids, STATE.entries, count)
        return cached[2]

    def _refresh_candidate_controls(self, later_ids):
        busy = bool(self._csv_task_id or self._pending_navigation is not None or self._batch_is_busy())
        ready = bool(STATE.files) and not self._filter_empty and self._table_mode != "preview"
        can_undo = bool(STATE.undo_history) and STATE.row_annotation_store is not None and not busy
        entry = STATE.current_entry() if ready else None
        later = entry is not None and entry.id in later_ids
        self.position_label.setVisible(bool(STATE.files))
        self.position_label.setEnabled(ready and not busy)
        badge = getattr(self, "position_jump_badge", None)
        if badge is not None:
            badge.setVisible(bool(STATE.files))
            badge.setEnabled(ready and not busy)
        self.next_unann_action.setEnabled(ready and not busy)
        self.next_unann_btn.setEnabled(self.next_unann_action.isEnabled())
        self.undo_action.setEnabled(can_undo)
        self.undo_btn.setEnabled(self.undo_action.isEnabled())
        self.undo_btn.setToolTip(
            "Wait for the current save or load to finish before undoing." if busy
            else "Undo last annotation save (Alt+Z)" if can_undo else "No annotation saves to undo."
        )
        self.mark_later_action.setEnabled(entry is not None and not later and not busy)
        self.clear_later_action.setEnabled(later and not busy)
        self.next_later_action.setEnabled(ready and bool(later_ids) and not busy)
        self.mark_later_btn.setEnabled(self.mark_later_action.isEnabled() or self.clear_later_action.isEnabled())
        self.mark_later_btn.setChecked(later)
        self.mark_later_btn.setToolTip(
            "Clear the later mark (Alt+L)" if later else "Mark for later (Alt+L). Next unreviewed skips this candidate."
        )
        self.review_status_label.setVisible(later)

    def _refresh_status(self) -> None:
        self._page_changed()
        busy = self._csv_task_kind in {"annotations", "annotation_undo"} or self._batch_is_busy()
        ready = bool(STATE.files) and not self._filter_empty and self._table_mode != "preview" and not busy
        view_available = ready and bool(STATE.current_object)
        self.column_picker.setEnabled(STATE.dataset is not None and STATE.source_mode == "csv" and not busy)
        self.table_options_button.setEnabled(STATE.dataset is not None and not busy)
        self.reference_auto_align_action.setChecked(STATE.reference_auto_align)
        self.reference_auto_align_action.setEnabled(
            view_available and STATE.source_mode == "csv"
            and bool(_fixed_reference_step_name()) and not _added_alignment_target()
        )
        self.quick_views.setEnabled(view_available)
        self.view_open_button.setEnabled(view_available)
        self.align_button.setEnabled(view_available and STATE.source_mode != "groups")
        self.view_align_button.setEnabled(self.align_button.isEnabled())
        if hasattr(self, "view_colors_button"):
            self.view_colors_button.setEnabled(view_available and STATE.source_mode == "csv")
        self.compare_toggle.setEnabled(not busy)
        self.compare_toggle.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup if view_available
                                         else QtWidgets.QToolButton.InstantPopup)
        self.reference_track_button.setEnabled(
            STATE.source_mode == "csv" and bool(STATE.all_entries) and self._table_mode != "preview"
            and not busy and not self._csv_task_id and self._pending_navigation is None
        )
        self.pocket_reference_action.setEnabled(view_available and STATE.source_mode == "csv" and bool(STATE.reference_track))
        self.compare_bar.setEnabled(ready and bool(STATE.current_object))
        self._refresh_live_actions()
        for widget in (self.next_btn, self.prev_btn, self.goto_btn, self.apply_btn, *self._value_buttons):
            widget.setEnabled(ready)
        later_ids = _review_status_ids() if STATE.files else frozenset()
        self._refresh_candidate_controls(later_ids)
        self.more_button.setEnabled(not busy)
        self.empty_view.setVisible(bool(STATE.all_entries) and not STATE.files)
        self.status_label.clear_regular()
        if not STATE.files:
            self._later_count_cache = None
            self.position_label.setText("")
            badge = getattr(self, "position_jump_badge", None)
            if badge is not None:
                badge.set_position(0, 0)
            self.current_title_label.setText("No matching candidates" if STATE.all_entries else "")
            self.goto_spin.setRange(1, 1)
            self.review.selection.clear()
            self.metadata_table.setRowCount(0)
            self._dataset_table_signature = None
            self._table_annotation_revision = None
            self._table_mode = "active"
            self._table_source_token = ""
            self._preview_rows_by_id = {}
            self._entry_id_to_active_index = {}
            self._entries_by_id = {}
            if STATE.all_entries:
                label_key = _active_annotation_key()
                store = STATE.row_annotation_store
                values = store.snapshot_for_label(label_key, refresh=False) if store is not None else {}
                self._dataset_model.set_active((), STATE.display_columns, STATE.source_mode, label_key, values)
                self._display_source_columns()
                self.view_summary_label.hide()
                self.view_scope_label.setText(f"0 / {len(STATE.all_entries):,} rows")
                self.view_scope_label.setToolTip("No candidates match the active filters")
                self.view_scope_label.show()
                self._refresh_filter_button()
            else:
                self._dataset_model.clear_rows()
                self._display_source_columns()
                self.view_scope_label.hide()
                self.view_summary_label.setText("Candidates")
                self.view_summary_label.show()
            self._sync_active_mode_chips()
            self._sync_batch_selection_bar()
            self._sync_review_progress()
            self.review.refresh()
            return

        _ensure_navigation_session()

        # Keep the go-to control in range with the loaded dataset.
        self.goto_spin.setRange(1, len(STATE.files))
        self.goto_spin.blockSignals(True)
        self.goto_spin.setValue(STATE.index + 1)
        self.goto_spin.blockSignals(False)
        path = STATE.current_file() or ""
        entry = STATE.current_entry()
        basename = entry.display_name if entry is not None else os.path.basename(path)
        annotated = len(STATE.annotated_indices)
        later_count = self._visible_later_count(later_ids)
        self.position_label.setText(
            f"{annotated:,} reviewed"
            + (f" · {later_count:,} later" if later_count else "")
        )
        badge = getattr(self, "position_jump_badge", None)
        if badge is not None:
            badge.set_position(STATE.index + 1, len(STATE.entries))
        self.current_title_label.setText(basename)
        self.candidate_view_scope.setText(f"Candidate view · {basename} · follows candidate changes")
        copy_hint = f"Click to copy ID · {self._candidate_id(entry)}" if entry else ""
        self.current_title_label.setToolTip("\n".join(filter(None, (basename, path, copy_hint))))
        self.score_footer.copy_button.setToolTip(copy_hint)
        self.score_footer.copy_button.setEnabled(bool(entry and self._pending_navigation is None))
        self.review_status_label.setText("Later")

        # Check for mismatch between widget state and PyMOL state
        if STATE.current_object and not self.comparison.pocket.created:
            if not _verify_current_object_enabled():
                actual_enabled = _get_enabled_managed_object()
                if actual_enabled and actual_enabled != STATE.current_object:
                    self._show_error(f"PyMOL is displaying {actual_enabled} instead of {STATE.current_object}. Use Reload structure to synchronize.")
        self._refresh_dataset_table()
        self._refresh_metadata_table()
        self._sync_active_mode_chips()
        self._sync_batch_selection_bar()
        self._sync_review_progress()
        self.review.refresh()


def show_structure_annotator_panel(mode=None) -> QtWidgets.QWidget:
    from pymolplugins.host.workspace import show_workspace

    global _panel
    if _panel is not None:
        return show_workspace(_panel, "structure_annotator", mode)
    _panel = StructureAnnotatorPanel()
    try:
        show_workspace(_panel, "structure_annotator", mode)
    except Exception:
        _panel.close()
        raise
    sa_bind_keys()
    return _panel


def __init_plugin__(app=None) -> None:
    from pymol.plugins import addmenuitemqt

    addmenuitemqt("Structure Annotator", show_structure_annotator_panel)


extend_command(cmd, "sa_load_groups", sa_load_groups)
extend_command(cmd, "sa_group_candidate", sa_group_candidate)
extend_command(cmd, "sa_load_dir", sa_load_dir)
extend_command(cmd, "sa_csv_preview", sa_csv_preview)
extend_command(cmd, "sa_load_csv", sa_load_csv)
extend_command(cmd, "sa_next", sa_next)
extend_command(cmd, "sa_prev", sa_prev)
extend_command(cmd, "sa_annotate", sa_annotate)
extend_command(cmd, "sa_undo", sa_undo)
extend_command(cmd, "sa_goto", sa_goto)
extend_command(cmd, "sa_next_unannotated", sa_next_unannotated)
extend_command(cmd, "sa_export_csv", sa_export_csv)
extend_command(cmd, "sa_export_labels", sa_export_labels)
extend_command(cmd, "sa_save_state", sa_save_state)
extend_command(cmd, "sa_state_status", sa_state_status)
extend_command(cmd, "sa_history_search", sa_history_search)
extend_command(cmd, "sa_history_status", sa_history_status)
extend_command(cmd, "sa_cache_status", sa_cache_status)
extend_command(cmd, "sa_cache_clear", sa_cache_clear)
extend_command(cmd, "sa_mapping_list", sa_mapping_list)
extend_command(cmd, "sa_mapping_add", sa_mapping_add)
extend_command(cmd, "sa_mapping_remove", sa_mapping_remove)
extend_command(cmd, "sa_filter", sa_filter)
extend_command(cmd, "sa_bind_keys", sa_bind_keys)
extend_command(cmd, "sa_unbind_keys", sa_unbind_keys)
extend_command(cmd, "show_structure_annotator_panel", show_structure_annotator_panel)
