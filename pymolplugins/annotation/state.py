"""Pure-Python state schema, immutable workflow records, and config validation for Structure Annotator.

This module is intentionally free of ``pymol`` and Qt imports so it can be
imported, tested, and hot-reloaded without capturing PyMOL/Qt module stubs.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional, Tuple, Union

from pymolplugins.core.math3d import validate_rigid_matrix
from pymolplugins.dataset.file_annotations import split_values as _split_values
from pymolplugins.dataset.filtering import validate_filter_presets
from pymolplugins.dataset.mapping_store import DEFAULT_PROFILE_NAME
from pymolplugins.dataset.materializer import MaterializedStructure
from pymolplugins.dataset.model import AnnotationDataset, AnnotationEntry
from pymolplugins.dataset.path_resolver import PathResolution
from pymolplugins.dataset.sources import AUTO_DELIMITER, DEFAULT_ENCODING
from pymolplugins.dataset.state_store import StateStoreError
from pymolplugins.navigation.model import NavigationSession

from .annotation_store import RowAnnotationStore
from .provenance import LoadedSourceVersion
from .reference_track import FirstStructure, validate_reference_tracks
from .review_config import validate_fields, validate_score_config
from .review_steps import validate_steps
from .review_alignment import ReviewAlignment
from .view_colors import validate_view_colors


STRUCTURE_PATTERN = r"^.+\.(?:pdb|cif)(?:\.gz)?$"
REVIEW_STATUS_LABEL = "__pymol_review_status__"
REVIEW_STATUS_LATER = "later"

_PERSISTED_STRING_FIELDS = (
    "pattern",
    "label_name",
    "values_text",
    "step_cmd",
)
_PERSISTED_BOOL_FIELDS = (
    "group_candidates",
    "auto_advance",
    "save_on_label_click",
    "show_source_row",
    "show_file_status",
    "keep_previous",
    "prefer_gz",
    "skip_annotated",
    "preload_enabled",
    "background_decompress_gz",
    "cache_enabled",
    "restore_last_dataset",
    "display_columns_selected",
    "reference_auto_align",
)
_PERSISTED_INT_BOUNDS = {
    "preload_ahead": (0, 20),
    "preload_interval_ms": (50, 5000),
}
_REVIEW_CHECKBOX_PREFERENCES = {
    "save_on_label_click": "save_on_label_click_cb",
    "auto_advance": "auto_advance_cb",
    "antibody_cdrs": "antibody_cdrs_cb",
    "reference_follows_view": "reference_follows_view_cb",
    "keep_previous": "keep_previous_cb",
    "prefer_gz": "prefer_gz_cb",
    "skip_annotated": "skip_annotated_cb",
    "preload_enabled": "preload_enabled_cb",
    "background_decompress_gz": "bg_decompress_cb",
    "cache_enabled": "cache_enabled_cb",
}
_REVIEW_ACTION_PREFERENCES = {
    "antibody_cdrs": "antibody_cdrs_action",
    "show_source_row": "show_source_row_action",
    "show_file_status": "show_file_status_action",
    "score_distributions": "column_profiles_action",
}
_REVIEW_SPIN_PREFERENCES = {
    "preload_ahead": "preload_ahead_spin",
    "preload_interval_ms": "preload_interval_spin",
}
_REVIEW_PREFERENCES_PREFIX = "structure_annotator/preferences/"
_REVIEW_VIEW_PREFERENCE_DEFAULTS = {
    "score_distributions": True,
    "antibody_cdrs": False,
    "reference_follows_view": True,
}
_PERSISTED_SOURCE_STRING_FIELDS = (
    "source_mode",
    "csv_path",
    "path_column",
    "id_column",
    "label_column",
    "reference_column",
    "csv_encoding",
    "csv_delimiter",
    "source_base",
    "mapping_profile",
    "mapping_target_format",
    "mapping_wsl_distribution",
    "stage_root",
    "stage_alias",
)


@dataclass(frozen=True)
class DatasetCamera:
    """PyMOL view and the displayed row's reversible first-structure transform."""

    view: tuple
    entry_id: str
    alignment: Optional[tuple] = None

    @classmethod
    def from_state(cls, saved):
        camera = (saved or {}).get("view", {}).get("camera")
        if not isinstance(camera, dict):
            return None
        view = camera.get("view")
        if not isinstance(view, list) or len(view) != 18:
            return None
        try:
            if not all(type(x) in (int, float) and math.isfinite(x) for x in view):
                return None
            if view[15] >= view[16]:
                return None
            validate_rigid_matrix((*view[:3], 0, *view[3:6], 0, *view[6:9], 0, 0, 0, 0, 1),
                                  tolerance=1e-3)
            alignment = camera.get("alignment")
            if alignment is not None:
                alignment = validate_rigid_matrix(alignment)
        except (TypeError, ValueError, OverflowError):
            return None
        return cls(tuple(view), camera.get("entry_id", ""), alignment)


@dataclass
class AnnotatorState:
    source_mode: str = "directory"
    group_candidates: bool = True
    scene_groups: list = field(default_factory=list)
    scene_parent: str = ""
    dataset_dir: str = "."
    csv_path: str = ""
    path_column: str = "structure_path"
    id_column: str = ""
    label_column: str = ""
    reference_column: str = ""
    reference_auto_align: bool = False
    reference_track: Union[Dict[str, object], List[Dict[str, object]]] = field(default_factory=dict)
    view_colors: Dict[str, object] = field(default_factory=dict)
    steps: list = field(default_factory=list)
    step_assets: dict = field(default_factory=dict)
    step_materialized: dict = field(default_factory=dict)
    step_context: dict = field(default_factory=dict)
    filter_presets: List[Dict[str, object]] = field(default_factory=list)
    sampling: Dict[str, object] = field(default_factory=dict)
    cluster_scope: Dict[str, object] = field(default_factory=dict)
    filtered_count: int = 0
    display_columns: List[str] = field(default_factory=list)
    csv_encoding: str = DEFAULT_ENCODING
    csv_delimiter: str = AUTO_DELIMITER
    source_base: str = ""
    mapping_profile: str = DEFAULT_PROFILE_NAME
    mapping_target_format: str = ""
    mapping_wsl_distribution: str = ""
    filter_text: str = ""
    sort_column: str = ""
    sort_descending: bool = False
    stage_root: str = ""
    stage_alias: str = ""
    pattern: str = STRUCTURE_PATTERN
    dataset: Optional[AnnotationDataset] = None
    dataset_generation: int = 0
    all_entries: List[AnnotationEntry] = field(default_factory=list)
    entries: List[AnnotationEntry] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    index: int = 0
    label_name: str = "quality"
    values_text: str = "Good,Bad"
    bucket_cmds: Dict[str, str] = field(default_factory=dict)
    step_cmd: str = "zoom {object}"
    auto_advance: bool = True
    save_on_label_click: bool = True
    show_source_row: bool = True
    show_file_status: bool = False
    keep_previous: bool = False
    prefer_gz: bool = True
    skip_annotated: bool = False  # Skip files that already have the current label
    preload_enabled: bool = True
    preload_ahead: int = 2
    preload_interval_ms: int = 250
    display_columns_selected: bool = False
    annotation_fields: List[dict] = field(default_factory=list)
    score_guidance: dict = field(default_factory=dict)
    background_decompress_gz: bool = True
    cache_enabled: bool = True
    restore_last_dataset: bool = False
    managed_objects: List[str] = field(default_factory=list)
    current_object: Optional[str] = None
    undo_history: List[dict] = field(default_factory=list)
    annotated_indices: set = field(default_factory=set)
    annotated_entry_ids: set = field(default_factory=set)
    annotation_generation: int = 0
    row_annotation_store: Optional[RowAnnotationStore] = None
    materialized_paths: Dict[str, MaterializedStructure] = field(default_factory=dict)
    loaded_source_versions: Dict[str, LoadedSourceVersion] = field(default_factory=dict)
    materialization_errors: Dict[str, str] = field(default_factory=dict)
    navigation_session: Optional[NavigationSession] = None
    navigation_generation: int = -1
    state_path: str = ""
    review_reference: dict = field(default_factory=dict)
    bundle_view: Optional[dict] = None
    fixed_camera: bool = True
    align_to_first: bool = True
    first_structure: Optional[FirstStructure] = None
    alignment: Optional[ReviewAlignment] = None
    camera_source: Optional[tuple] = None
    dataset_camera: Optional[DatasetCamera] = None

    def values(self) -> List[str]:
        return _split_values(self.values_text) or ["Good", "Bad"]

    def current_file(self) -> Optional[str]:
        if not self.files:
            return None
        if self.navigation_session is not None:
            self.index = self.navigation_session.cursor
        return self.files[self.index % len(self.files)]

    def current_entry(self) -> Optional[AnnotationEntry]:
        if not self.entries:
            return None
        if self.navigation_session is not None:
            self.index = self.navigation_session.cursor
        return self.entries[self.index % len(self.entries)]

    def current_entry_id(self) -> str:
        entry = self.current_entry()
        return entry.id if entry is not None else ""


_DEFAULT_STATE = AnnotatorState()


def ensure_state_fields(state: AnnotatorState) -> AnnotatorState:
    """Back-fill any dataclass fields added by newer versions when reusing ``STATE`` on reload."""
    if not hasattr(state, "view_colors"):
        state.view_colors = {}
    for state_field in fields(AnnotatorState):
        if not hasattr(state, state_field.name):
            setattr(
                state,
                state_field.name,
                copy.deepcopy(getattr(_DEFAULT_STATE, state_field.name)),
            )
    return state


@dataclass(frozen=True)
class _MaterializationContext:
    """Immutable I/O settings captured before a background job is submitted."""

    generation: int
    cache_enabled: bool
    stage_root: str
    stage_alias: str


@dataclass(frozen=True)
class _ParkedManagedObject:
    original: str
    parked: str
    enabled: bool


@dataclass(frozen=True)
class _StagedPathResolution(PathResolution):
    """Path result carrying one already-validated worker stat observation."""

    staged_source_identity: Optional[object] = field(
        default=None, compare=False, repr=False
    )


@dataclass(frozen=True)
class _StageCoordinates:
    root: str
    source: str
    alias: str
    relative: str


@dataclass(frozen=True)
class _StageOutcome:
    observed: Optional[object]
    error: Optional[BaseException]
    method: str


class _CsvPreparationCancelled(RuntimeError):
    """Raised at safe phase boundaries after a Qt cancellation request."""


@dataclass(frozen=True)
class _CsvFileFingerprint:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: Optional[int] = None


@dataclass(frozen=True)
class _CsvRuntimeContext:
    source_mode: str
    csv_path: str
    path_column: str
    id_column: str
    display_columns: Tuple[str, ...]
    csv_encoding: str
    csv_delimiter: str
    source_base: str
    mapping_profile: str
    stage_root: str
    stage_alias: str
    filter_text: str
    sort_column: str
    sort_descending: bool
    cache_enabled: bool
    label_name: str
    materialization_generation: int
    annotation_fields: tuple = ()
    score_guidance: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    index: int = 0
    entry_id: str = ""
    dataset_dir: str = ""
    step_materialized: dict = field(default_factory=dict)
    review_preferences: dict = field(default_factory=dict)


@dataclass(frozen=True)
class _PreparedCsvPreview:
    payload: Dict[str, object]
    source_fingerprint: _CsvFileFingerprint
    dataset: Optional[AnnotationDataset] = None
    review_signatures: tuple = ()


@dataclass(frozen=True)
class _PreparedCsvLoad:
    dataset: AnnotationDataset
    active_entries: Tuple[AnnotationEntry, ...]
    payload: Dict[str, object]
    persisted_config: Optional[Dict[str, object]]
    mapping_profile: str
    source_base: str
    stage_root: str
    stage_alias: str
    filter_text: str
    sort_column: str
    sort_descending: bool
    requested_index: int
    requested_entry: str
    selected_entry: Optional[AnnotationEntry]
    preflight_materialized: Optional[MaterializedStructure]
    row_annotation_store: RowAnnotationStore
    annotated_entry_ids: Tuple[str, ...]
    source_fingerprint: _CsvFileFingerprint
    navigation_session: Optional[NavigationSession] = None
    target_format: str = ""
    wsl_distribution: str = ""
    state_path: str = ""
    review_config: dict = field(default_factory=dict)
    bundle_view: Optional[dict] = None
    step_assets: dict = field(default_factory=dict)
    step_materialized: dict = field(default_factory=dict)
    alignment: Optional[ReviewAlignment] = None
    dataset_camera: Optional[DatasetCamera] = None


@dataclass(frozen=True)
class _DirectoryScanWarning:
    relative_path: str
    error: str


@dataclass(frozen=True)
class _DirectoryScanDiagnostics:
    scope: str = "recursive"
    deduplicated_count: int = 0
    skipped_annotated_count: int = 0
    warnings: Tuple[_DirectoryScanWarning, ...] = ()

    @property
    def unreadable_count(self) -> int:
        return len(self.warnings)


@dataclass(frozen=True)
class _PreparedDirectoryLoad:
    dataset: AnnotationDataset
    entries: tuple
    config: dict
    index: int
    materialized: MaterializedStructure
    annotation_store: RowAnnotationStore
    annotated_ids: frozenset
    navigation_session: NavigationSession
    state_path: str
    alignment: Optional[ReviewAlignment] = None
    dataset_camera: Optional[DatasetCamera] = None
    restore_saved: bool = True
    scan_diagnostics: Optional[_DirectoryScanDiagnostics] = None
    scan_warnings: tuple = ()


def _validate_persisted_config(raw: object) -> Dict[str, object]:
    if not isinstance(raw, dict):
        raise StateStoreError("state config must be a JSON object")
    config: Dict[str, object] = {}
    try:
        if "steps" in raw:
            config["steps"] = validate_steps(raw["steps"], raw.get("step_cmd", ""))
        if "reference_track" in raw:
            config["reference_track"] = validate_reference_tracks(raw["reference_track"])
        if "view_colors" in raw:
            config["view_colors"] = validate_view_colors(raw["view_colors"])
        if "annotation_fields" in raw:
            config["annotation_fields"] = validate_fields(raw["annotation_fields"])
        if "score_guidance" in raw:
            config["score_guidance"] = validate_score_config(raw["score_guidance"])
        if "filter_presets" in raw:
            config["filter_presets"] = validate_filter_presets(raw["filter_presets"])
    except ValueError as exc:
        raise StateStoreError(str(exc)) from exc
    for name in _PERSISTED_STRING_FIELDS:
        if name not in raw:
            continue
        value = raw[name]
        if not isinstance(value, str):
            raise StateStoreError(f"config.{name} must be a string")
        if len(value) > 256 * 1024:
            raise StateStoreError(f"config.{name} is too large")
        config[name] = value
    for name in _PERSISTED_SOURCE_STRING_FIELDS:
        if name not in raw:
            continue
        value = raw[name]
        if not isinstance(value, str) or len(value) > 4096:
            raise StateStoreError(f"config.{name} must be a bounded string")
        config[name] = value
    if "source_mode" in config and config["source_mode"] not in {"directory", "csv", "groups"}:
        raise StateStoreError("config.source_mode must be directory or csv")
    if "display_columns" in raw:
        columns = raw["display_columns"]
        if (
            not isinstance(columns, list)
            or len(columns) > 1000
            or any(not isinstance(value, str) or len(value) > 4096 for value in columns)
        ):
            raise StateStoreError("config.display_columns must be bounded strings")
        config["display_columns"] = list(columns)
    for name in _PERSISTED_BOOL_FIELDS:
        if name not in raw:
            continue
        value = raw[name]
        if type(value) is not bool:
            raise StateStoreError(f"config.{name} must be a boolean")
        config[name] = value
    for name, (minimum, maximum) in _PERSISTED_INT_BOUNDS.items():
        if name not in raw:
            continue
        value = raw[name]
        if type(value) is not int or not minimum <= value <= maximum:
            raise StateStoreError(
                f"config.{name} must be an integer in {minimum}..{maximum}"
            )
        config[name] = value
    if "bucket_cmds" in raw:
        commands = raw["bucket_cmds"]
        if not isinstance(commands, dict):
            raise StateStoreError("config.bucket_cmds must be a JSON object")
        if len(commands) > 100:
            raise StateStoreError("config.bucket_cmds contains too many entries")
        clean_commands = {}
        for key, value in commands.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise StateStoreError(
                    "config.bucket_cmds keys and values must be strings"
                )
            if len(key) > 1024 or len(value) > 256 * 1024:
                raise StateStoreError("config.bucket_cmds entry is too large")
            clean_commands[key] = value
        config["bucket_cmds"] = clean_commands
    return config


def _validate_persisted_position(raw: object) -> Dict[str, object]:
    if not isinstance(raw, dict):
        raise StateStoreError("state position must be a JSON object")
    index = raw.get("index", 0)
    filename = raw.get("file", "")
    entry_id = raw.get("entry_id", "")
    if type(index) is not int or index < 0:
        raise StateStoreError("position.index must be a non-negative integer")
    if not isinstance(filename, str) or len(filename) > 4096:
        raise StateStoreError("position.file must be a string")
    if not isinstance(entry_id, str) or len(entry_id) > 4096:
        raise StateStoreError("position.entry_id must be a string")
    return {
        "index": index,
        "file": filename.replace("\\", "/"),
        "entry_id": entry_id,
    }


def _completion_query(text: str, separator: str = "") -> str:
    """Return the active token used for fuzzy completion."""

    value = str(text)
    if separator:
        value = value.rsplit(separator, 1)[-1]
    return value.strip()


def _replace_completion_token(text: str, completion: str, separator: str = "") -> str:
    """Replace only the active token in a delimited input field."""

    value = str(completion)
    current = str(text)
    if not separator or separator not in current:
        return value
    prefix = current.rsplit(separator, 1)[0].rstrip()
    return prefix + separator + value


__all__ = [
    "AnnotatorState",
    "REVIEW_STATUS_LABEL",
    "REVIEW_STATUS_LATER",
    "STRUCTURE_PATTERN",
    "_CsvFileFingerprint",
    "_CsvPreparationCancelled",
    "_CsvRuntimeContext",
    "_DEFAULT_STATE",
    "_DirectoryScanDiagnostics",
    "_DirectoryScanWarning",
    "_MaterializationContext",
    "_PERSISTED_BOOL_FIELDS",
    "_PERSISTED_INT_BOUNDS",
    "_PERSISTED_SOURCE_STRING_FIELDS",
    "_PERSISTED_STRING_FIELDS",
    "_ParkedManagedObject",
    "_PreparedCsvLoad",
    "_PreparedCsvPreview",
    "_PreparedDirectoryLoad",
    "_REVIEW_ACTION_PREFERENCES",
    "_REVIEW_CHECKBOX_PREFERENCES",
    "_REVIEW_PREFERENCES_PREFIX",
    "_REVIEW_SPIN_PREFERENCES",
    "_REVIEW_VIEW_PREFERENCE_DEFAULTS",
    "_StageCoordinates",
    "_StageOutcome",
    "_StagedPathResolution",
    "_completion_query",
    "_replace_completion_token",
    "_validate_persisted_config",
    "_validate_persisted_position",
    "ensure_state_fields",
]
