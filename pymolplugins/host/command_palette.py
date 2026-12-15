"""Global modeless Command Palette for PymolPlugins (``pp_palette`` / Ctrl+Shift+P).

Provides bilingual (English + Chinese) fuzzy discovery, safe preview with
editable command arguments and Undo guidance, and non-blocking execution for
GUI workspaces, common tasks, commands, and presets.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import sys
import traceback
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import unicodedata

from pymol import cmd

try:
    from pymol.Qt import QtCore, QtGui, QtWidgets

    _QT_AVAILABLE = QtWidgets is not None and QtCore is not None
except Exception:
    QtCore = None
    QtGui = None
    QtWidgets = None
    _QT_AVAILABLE = False

from pymolplugins.core.exec_checked import _execute_checked
from pymolplugins.core.ui_actions import has_ui_action, invoke_ui_action
from pymolplugins.host.help_catalog import all_help_entries


_palette_dialog = None
_RECENT_IDS: List[str] = []
_MAX_RECENT = 12
_MIN_FILTER_SCORE = 45.0
_KIND_PRIORITY = {"gui": 0, "task": 1, "command": 2}
_PLACEHOLDER_OBJECTS = ("model", "complex", "oligomer", "trimer")


def _normalize_text(value: Any) -> str:
    """Normalize English and Chinese search text while preserving Unicode letters."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\W_]+", " ", text, flags=re.UNICODE).strip()


def _record_recent(entry_id: str) -> None:
    """Record *entry_id* at the front of the bounded MRU history."""
    key = str(entry_id or "").strip()
    if not key:
        return
    if key in _RECENT_IDS:
        _RECENT_IDS.remove(key)
    _RECENT_IDS.insert(0, key)
    del _RECENT_IDS[_MAX_RECENT:]


def _current_scene_objects() -> Tuple[str, ...]:
    """Return currently loaded PyMOL object names safely without failing headless."""
    try:
        from pymolplugins.presentation.presets import loaded_molecules

        names = loaded_molecules(cmd)
        if names:
            return tuple(str(name) for name in names)
    except Exception:
        pass
    try:
        names = cmd.get_names("objects") if hasattr(cmd, "get_names") else ()
        return tuple(str(name) for name in (names or ()))
    except Exception:
        return ()


def _substitute_scene_object(template: str, scene_objects: Sequence[str]) -> str:
    """Replace generic placeholder object names when a real scene object is loaded."""
    text = str(template or "").strip()
    if not text or not scene_objects:
        return text
    first = str(scene_objects[0]).strip()
    if not first:
        return text
    loaded_set = {str(name) for name in scene_objects}
    for placeholder in _PLACEHOLDER_OBJECTS:
        if placeholder in loaded_set:
            continue
        pattern = r"(?<![\w.])" + re.escape(placeholder) + r"(?![\w.])"
        updated = re.sub(pattern, first, text, count=1)
        if updated != text:
            return updated
    return text


def _invoke_host(function_name: str, *args: Any, **kwargs: Any) -> Any:
    """Invoke a Host plugin callback lazily without introducing cross-layer edges."""
    from . import plugin as host_plugin

    fn = getattr(host_plugin, function_name)
    return fn(*args, **kwargs)


def _open_annotator() -> Any:
    if has_ui_action("structure_annotator"):
        return invoke_ui_action("structure_annotator")
    return _invoke_host("show_structure_annotator_from_toolkit")


def _open_collections() -> Any:
    if has_ui_action("structure_collections"):
        return invoke_ui_action("structure_collections")
    if hasattr(cmd, "do"):
        return cmd.do("pp_collections")
    return None


def _open_show_presets(tab: Optional[str] = None) -> Any:
    if has_ui_action("show_presets"):
        return invoke_ui_action("show_presets", tab=tab) if tab else invoke_ui_action("show_presets")
    from .show_presets import show_presets

    return show_presets(tab=tab)


# Use the live review controls so the palette follows the same enablement,
# selection and persistence rules as the docked and floating workspaces.
_REVIEW_ACTIONS = (
    ("filter_button", "Filter / sort candidates", "筛选 排序", ""),
    ("next_btn", "Next candidate", "下一条 下一个", "Alt+Right"),
    ("prev_btn", "Previous candidate", "上一条 上一个", "Alt+Left"),
    ("next_unann_btn", "Next unreviewed", "未审阅 未标注", ""),
    ("save_button", "Save annotation draft", "保存 标注 草稿 批量", "Save"),
    ("undo_btn", "Undo annotation save", "撤销 标注", "Alt+Z"),
    ("batch_mark_later_btn", "Mark selected for later", "选区 批量 稍后", ""),
)


def _review_actions():
    for name, title, keywords, binding in _REVIEW_ACTIONS:
        yield {
            "id": f"review:{name}",
            "kind": "gui",
            "category": "review",
            "title": title,
            "subtitle": "Structure Annotator",
            "keywords": ("review", "审阅", *keywords.split()),
            "review_control": name,
            "binding": binding,
        }


def _review_state(entry):
    module = sys.modules.get("pymolplugins.annotation.plugin")
    panel = getattr(module, "_panel", None)
    if not _is_widget_alive(panel) or panel._closed or not panel.isVisible():
        return None, "Open Structure Annotator first.", None
    if panel._csv_task_id or panel._pending_navigation or panel._batch_is_busy():
        return None, "Wait for the current review operation to finish.", None
    if module.STATE.dataset is None or not panel.dataset_table.isVisible():
        return None, "Open a dataset in the candidate table first.", None

    name = entry["review_control"]
    saving = name == "save_button"
    button = panel.review.form.save_button if saving else getattr(panel, name)
    token = (id(panel), module.STATE.dataset_generation)
    scope = ""
    if saving or name == "batch_mark_later_btn":
        selected = panel._selected_table_entry_ids()
        if saving and (not selected or selected != panel.review.targets()):
            return None, "Select the rows to annotate first.", None
        if not saving and len(selected) < 2:
            return None, "Select at least two rows in the candidate table.", None
        scope = f"{len(selected)} selected"
        token += (selected,)
    if not button.isVisible() or not button.isEnabled():
        reason = "Complete the annotation draft first." if saving else ""
        if name == "undo_btn":
            reason = button.toolTip()
        return None, reason or "Unavailable in the current review.", None
    binding = _review_binding(panel, entry["binding"])
    return button, " · ".join(filter(None, (scope, binding))), token


def _review_binding(panel, binding):
    if not binding:
        return ""
    sequence = QtGui.QKeySequence(QtGui.QKeySequence.Save if binding == "Save" else binding)
    shortcut_type = getattr(QtWidgets, "QShortcut", None) or QtGui.QShortcut
    shortcuts = getattr(panel._qt_shortcuts, "shortcuts", ())
    active = next((key for key in shortcuts if key.isEnabled() and key.key() == sequence), None)
    if active is None:
        return ""
    matches = [key for key in panel.window().findChildren(shortcut_type)
               if key.isEnabled() and key.key() == sequence]
    label = active.key().toString(QtGui.QKeySequence.NativeText)
    return f"{label} (shortcut conflict)" if len(matches) > 1 else label


def _default_gui_actions() -> List[Dict[str, Any]]:
    """Curated GUI quick-launch actions with bilingual keywords."""
    return [
        {
            "id": "gui:annotator",
            "title": "Open Structure Annotator",
            "subtitle": "Review, filter, score, and annotate structure directories, CSV tables, or scene groups.",
            "category": "gui",
            "kind": "gui",
            "usage": "Plugin > PymolPlugins > Review structures…",
            "example": "",
            "mutates": False,
            "undo": None,
            "keywords": (
                "annotator",
                "structure annotator",
                "review",
                "label",
                "csv",
                "scores",
                "标注",
                "结构标注",
                "审阅",
                "评分表",
            ),
            "action": _open_annotator,
            "command_template": "",
        },
        {
            "id": "gui:collections",
            "title": "Open Structure Collections",
            "subtitle": "Sample, cluster, preview, and batch-render a structure manifest.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_collections [manifest=PATH]",
            "example": "pp_collections",
            "mutates": False,
            "undo": None,
            "keywords": (
                "collections",
                "structure collections",
                "sample",
                "cluster",
                "manifest",
                "结构集合",
                "抽样",
                "聚类",
            ),
            "action": _open_collections,
            "command_template": "pp_collections",
        },
        {
            "id": "gui:show_presets",
            "title": "Show Scene View Presets",
            "subtitle": "Open Structure views to apply overview, interface, membrane, surface, or lighting presets.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_view [PRESET, OBJECT]",
            "example": "pp_view",
            "mutates": False,
            "undo": "Apply Cartoon or Undo last style in Structure views.",
            "keywords": (
                "view",
                "views",
                "presets",
                "scene view",
                "interface",
                "cartoon",
                "surface",
                "lighting",
                "显示预设",
                "场景视图",
                "界面",
                "表面",
                "光照",
            ),
            "action": lambda: _open_show_presets(),
            "command_template": "pp_view",
        },
        {
            "id": "gui:residue_coloring",
            "title": "Residue Layer Coloring",
            "subtitle": "Open View > Color to color CoreToSurf layers, SASA/RSA exposure, hydropathy, or contacts.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_residues [SELECTION, mode=layers|rsa|hydropathy|exposed|contacts]",
            "example": "pp_residues",
            "mutates": False,
            "undo": "Use Undo last style in View > Color, or run pp_residue_clear.",
            "keywords": (
                "residue",
                "residues",
                "layer",
                "coloring",
                "color",
                "coretosurf",
                "sasa",
                "rsa",
                "hydropathy",
                "burial",
                "残基",
                "分层着色",
                "核心",
                "表面",
                "疏水",
                "暴露度",
            ),
            "action": lambda: _open_show_presets("color"),
            "command_template": "pp_residues",
        },
        {
            "id": "gui:compare_align",
            "title": "Compare / Align Loaded Objects",
            "subtitle": "Open the modeless comparison window to align objects and inspect mutations or contacts.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_align [MOBILE, REFERENCE]",
            "example": "pp_align",
            "mutates": False,
            "undo": "Clear comparison in the window, or pp_undo for scripted alignment.",
            "keywords": (
                "compare",
                "align",
                "alignment",
                "superpose",
                "rmsd",
                "mutations",
                "对齐",
                "结构对齐",
                "比较",
                "差异",
            ),
            "action": lambda: _invoke_host("show_comparison_from_toolkit"),
            "command_template": "pp_align",
        },
        {
            "id": "gui:batch_processing",
            "title": "Batch Processing",
            "subtitle": "Configure reference or paired file/CSV batch recipes with preview before execution.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_batch [A_INPUT, B_INPUT, output=DIR]",
            "example": "pp_batch",
            "mutates": False,
            "undo": "Source files are retained; Stop halts cleanly between steps.",
            "keywords": (
                "batch",
                "batch processing",
                "files",
                "paired",
                "csv",
                "批量处理",
                "批处理",
                "配对",
            ),
            "action": lambda: _invoke_host("show_batch_processing_from_toolkit"),
            "command_template": "pp_batch",
        },
        {
            "id": "gui:rfd4",
            "title": "RFD4 · Proteina",
            "subtitle": "Open the bundled RFD4 Studio design workflow panel.",
            "category": "gui",
            "kind": "gui",
            "usage": "Plugin > PymolPlugins > RFD4 · Proteina",
            "example": "",
            "mutates": False,
            "undo": None,
            "keywords": (
                "rfd4",
                "proteina",
                "rfdiffusion",
                "studio",
                "design",
                "蛋白设计",
            ),
            "action": lambda: _invoke_host("show_rfd4_from_toolkit"),
            "command_template": "",
        },
        {
            "id": "gui:interactive_focus",
            "title": "Toggle Click to Focus",
            "subtitle": "Turn interactive click-to-focus contact inspection on or off in the 3D viewport.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_view focus",
            "example": "pp_view focus",
            "mutates": True,
            "undo": "Run pp_view focus again to turn click-to-focus off.",
            "keywords": (
                "focus",
                "click to focus",
                "interactive focus",
                "contacts",
                "聚焦",
                "点击聚焦",
            ),
            "action": lambda: _invoke_host("toggle_interactive_focus"),
            "command_template": "pp_view focus",
        },
        {
            "id": "gui:wizard",
            "title": "Getting Started Wizard",
            "subtitle": "Open the modeless step-by-step introduction to loading data, reviewing, and tools.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_wizard [welcome|data|review|tools|finish]",
            "example": "pp_wizard",
            "mutates": False,
            "undo": None,
            "keywords": (
                "wizard",
                "getting started",
                "guide",
                "introduction",
                "tutorial",
                "help",
                "入门",
                "向导",
                "指南",
                "帮助",
            ),
            "action": lambda: _invoke_host("pp_wizard"),
            "command_template": "pp_wizard",
        },
        {
            "id": "gui:doctor",
            "title": "Run Doctor Diagnostics",
            "subtitle": "Inspect Host PyMOL APIs, command ownership, cache paths, and optional backends.",
            "category": "gui",
            "kind": "gui",
            "usage": "pp_doctor [check_worker=0|1]",
            "example": "pp_doctor check_worker=0",
            "mutates": False,
            "undo": None,
            "keywords": (
                "doctor",
                "diagnostics",
                "diagnose",
                "health",
                "conflicts",
                "check",
                "诊断",
                "环境检查",
            ),
            "action": lambda: _invoke_host("pp_doctor", check_worker=0),
            "command_template": "pp_doctor check_worker=0",
        },
    ]


def _normalize_palette_entry(raw: Dict[str, Any], scene_objects: Sequence[str]) -> Dict[str, Any]:
    """Normalize either a curated GUI action or a help_catalog entry into the palette schema."""
    raw_kind = str(raw.get("kind") or "command").strip().lower()
    if raw_kind in ("gui", "task", "command"):
        kind = raw_kind
    else:
        kind = "command"

    name = str(raw.get("name") or "").strip()
    title = str(raw.get("title") or "").strip()
    if not title:
        if raw_kind == "task":
            title = name.title() if name else "Task"
        else:
            title = name or str(raw.get("id") or "Command")

    entry_id = str(raw.get("id") or "").strip()
    if not entry_id:
        prefix = raw_kind if raw_kind in ("gui", "task", "preset", "command") else kind
        entry_id = f"{prefix}:{name or title}"

    subtitle = str(raw.get("subtitle") or raw.get("purpose") or "").strip()
    category = str(raw.get("category") or (kind if kind != "command" else "toolkit")).strip()
    usage = str(raw.get("usage") or raw.get("minimal_usage") or "").strip()
    example = str(raw.get("example") or "").strip()
    mutates = bool(raw.get("mutates", False))
    undo_val = raw.get("undo")
    undo = None if undo_val is None else str(undo_val)

    kw_list: List[str] = []
    for source in (raw.get("keywords", ()), raw.get("aliases", ())):
        for token in source or ():
            text = str(token).strip()
            if text and text not in kw_list:
                kw_list.append(text)
    if raw_kind == "preset" and "preset" not in kw_list:
        kw_list.append("preset")
    if name and name != title and name not in kw_list:
        kw_list.insert(0, name)

    action = raw.get("action")
    if not callable(action):
        action = None

    if "command_template" in raw and raw["command_template"] is not None:
        template = str(raw["command_template"]).strip()
    elif example and not example.startswith("Plugin >"):
        template = example
    elif usage and not usage.startswith("Plugin >"):
        template = usage
    else:
        template = ""
    if template:
        template = _substitute_scene_object(template, scene_objects)

    return {
        "id": entry_id,
        "title": title,
        "subtitle": subtitle,
        "category": category,
        "kind": kind,
        "usage": usage or template,
        "example": example or template,
        "mutates": mutates,
        "undo": undo,
        "keywords": tuple(kw_list),
        "action": action,
        "command_template": template,
        **{key: raw[key] for key in ("review_control", "binding") if key in raw},
    }


def build_palette_entries(
    catalog_entries: Optional[Iterable[Dict[str, Any]]] = None,
    gui_actions: Optional[Iterable[Dict[str, Any]]] = None,
    recent_ids: Sequence[str] = (),
    scene_objects: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Merge curated GUI quick-launch actions with help_catalog tasks, commands, and presets."""
    actions = list(_default_gui_actions()) if gui_actions is None else list(gui_actions)
    if gui_actions is None:
        actions.extend(_review_actions())
    catalog = list(all_help_entries()) if catalog_entries is None else list(catalog_entries)

    merged: List[Dict[str, Any]] = []
    seen_ids = set()
    for raw in actions + catalog:
        if not isinstance(raw, dict):
            continue
        entry = _normalize_palette_entry(raw, scene_objects)
        if entry["id"] in seen_ids:
            continue
        seen_ids.add(entry["id"])
        merged.append(entry)

    if recent_ids:
        recent_order = {str(item_id): idx for idx, item_id in enumerate(recent_ids)}
        merged.sort(
            key=lambda item: (
                0 if item["id"] in recent_order else 1,
                recent_order.get(item["id"], 0),
                _KIND_PRIORITY.get(item["kind"], 9),
            )
        )
    return merged


def _entry_candidates(entry: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Return normalized (primary, all) searchable strings for one palette entry."""
    primary_raw = [entry.get("title", "")]
    entry_id = str(entry.get("id", ""))
    if ":" in entry_id:
        primary_raw.append(entry_id.split(":", 1)[1])
    primary_raw.extend(entry.get("keywords", ()))

    secondary_raw = [
        entry.get("subtitle", ""),
        entry.get("category", ""),
        entry.get("kind", ""),
        entry.get("usage", ""),
        entry.get("command_template", ""),
    ]

    primary: List[str] = []
    for raw in primary_raw:
        norm = _normalize_text(raw)
        if norm:
            primary.append(norm)
            if norm.startswith("pp "):
                primary.append(norm[3:])

    all_values = list(primary)
    for raw in secondary_raw:
        norm = _normalize_text(raw)
        if norm:
            all_values.append(norm)
            if norm.startswith("pp "):
                all_values.append(norm[3:])
    return primary, all_values


def _score_entry(
    query: str,
    entry: Dict[str, Any],
    recent_rank: Optional[int],
) -> float:
    """Compute a bilingual fuzzy/substring/token relevance score."""
    primary, all_values = _entry_candidates(entry)
    best = 0.0

    for candidate in primary:
        if query == candidate:
            best = max(best, 115.0)
        elif candidate.startswith(query):
            best = max(best, 98.0)
        elif query in candidate:
            best = max(best, 88.0)
        elif candidate in query and len(candidate) >= 2:
            best = max(best, 82.0)
        else:
            ratio = SequenceMatcher(None, query, candidate).ratio()
            best = max(best, 68.0 * ratio)

    for candidate in all_values[len(primary):]:
        if query == candidate:
            best = max(best, 92.0)
        elif candidate.startswith(query):
            best = max(best, 82.0)
        elif query in candidate:
            best = max(best, 74.0)
        else:
            ratio = SequenceMatcher(None, query, candidate).ratio()
            best = max(best, 56.0 * ratio)

    tokens = [tok for tok in query.split() if tok]
    if len(tokens) > 1:
        combined = " ".join(all_values)
        matched_tokens = sum(1 for tok in tokens if tok in combined)
        coverage = matched_tokens / len(tokens)
        if coverage == 1.0:
            best = max(best, 94.0)
        else:
            best += 10.0 * coverage

    if best < _MIN_FILTER_SCORE:
        return best

    if entry.get("kind") == "gui":
        best += 5.0
    elif entry.get("kind") == "task":
        best += 3.0

    if recent_rank is not None:
        best += max(1.0, 4.0 - 0.25 * recent_rank)
    return best


def filter_palette_entries(
    entries: Sequence[Dict[str, Any]],
    query: str,
    *,
    recent_ids: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Filter and rank palette entries for English and Chinese queries.

    When *query* is empty, recent MRU items appear first, followed by GUI quick
    actions, common tasks, and commands/presets.
    """
    items = list(entries)
    recent_order = {str(item_id): idx for idx, item_id in enumerate(recent_ids)}
    raw = str(query or "").strip()
    normalized = _normalize_text(raw)

    if not normalized:
        if raw:
            return []
        indexed = list(enumerate(items))
        indexed.sort(
            key=lambda pair: (
                0 if pair[1]["id"] in recent_order else 1,
                recent_order.get(pair[1]["id"], 0),
                _KIND_PRIORITY.get(pair[1]["kind"], 9),
                pair[0],
            )
        )
        return [entry for _, entry in indexed]

    scored: List[Tuple[float, int, int, Dict[str, Any]]] = []
    for index, entry in enumerate(items):
        score = _score_entry(normalized, entry, recent_order.get(entry["id"]))
        if score >= _MIN_FILTER_SCORE:
            scored.append(
                (
                    -score,
                    _KIND_PRIORITY.get(entry.get("kind", "command"), 9),
                    index,
                    entry,
                )
            )
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [entry for _, _, _, entry in scored]


def _pymol_main_window():
    """Locate the PyMOL Qt main window if available."""
    try:
        from pymol.gui import get_qtwindow

        window = get_qtwindow()
        if _QT_AVAILABLE and isinstance(window, QtWidgets.QWidget):
            return window
    except Exception:
        pass
    host_module = sys.modules.get("pmg_qt.pymol_qt_gui")
    window = getattr(host_module, "window", None)
    if _QT_AVAILABLE and isinstance(window, QtWidgets.QWidget):
        return window
    return None


def _is_widget_alive(widget: Any) -> bool:
    if widget is None:
        return False
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


def _format_item_label(entry: Dict[str, Any], is_recent: bool) -> str:
    kind_labels = {"gui": "Tool", "task": "Task", "command": "Command"}
    kind_text = kind_labels.get(entry.get("kind", "command"), "Command")
    category = str(entry.get("category") or "").strip()
    safety = "Modifies scene" if entry.get("mutates") else "Read-only"
    parts = [kind_text]
    if category and category.lower() != kind_text.lower() and category.lower() != "gui":
        parts.append(category)
    if "review_control" not in entry:
        parts.append(safety)
    if is_recent:
        parts.insert(0, "Recent")
    return f"{entry['title']}   ·   {' · '.join(parts)}"


_DialogBase = QtWidgets.QDialog if _QT_AVAILABLE else object


class CommandPaletteDialog(_DialogBase):
    """Non-modal global Command Palette dialog with bilingual search and Undo preview."""

    def __init__(
        self,
        parent=None,
        *,
        command_runner: Optional[Callable[[str], Any]] = None,
        entries: Optional[Sequence[Dict[str, Any]]] = None,
    ):
        if not _QT_AVAILABLE:
            raise RuntimeError("Qt is not available; CommandPaletteDialog requires PyMOL Qt.")
        super().__init__(parent)
        from pymolplugins.ui.panel_style import (
            ErrorBanner,
            InlineFeedbackBar,
            ScopeBadge,
            apply_style,
        )
        from pymolplugins.ui.tokens import SPACING

        self._command_runner = command_runner
        self._custom_entries = list(entries) if entries is not None else None
        self._all_entries: List[Dict[str, Any]] = []
        self._filtered_entries: List[Dict[str, Any]] = []
        self._current_entry: Optional[Dict[str, Any]] = None
        self._open_generation = 0

        self.setWindowTitle("Command Palette · PymolPlugins")
        self.setModal(False)
        self.resize(660, 540)
        self.setMinimumSize(520, 420)
        apply_style(self, "commandPalette")

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(SPACING["lg"], SPACING["md"], SPACING["lg"], SPACING["md"])
        root.setSpacing(SPACING["sm"])

        # Top context row: title + shortcut signifier + live scene ScopeBadge
        header = QtWidgets.QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(SPACING["sm"])
        title_label = QtWidgets.QLabel("Command Palette", self)
        title_label.setObjectName("datasetTitle")
        palette_key = QtGui.QKeySequence("Ctrl+Shift+P").toString(QtGui.QKeySequence.NativeText)
        shortcut_hint = QtWidgets.QLabel(f"{palette_key} · ↑/↓ Move · Enter Run · Esc Close", self)
        shortcut_hint.setProperty("role", "muted")
        self.scene_badge = ScopeBadge("No structures loaded", tone="scene", parent=self)
        header.addWidget(title_label)
        header.addWidget(shortcut_hint, 1)
        header.addWidget(self.scene_badge, 0, QtCore.Qt.AlignRight)
        root.addLayout(header)

        # Live bilingual search input
        self.search_input = QtWidgets.QLineEdit(self)
        self.search_input.setObjectName("commandPaletteSearch")
        self.search_input.setPlaceholderText(
            "Search commands, tools, presets… (Chinese / English)"
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName("Search commands, tools, and presets")
        self.search_input.textChanged.connect(self._on_query_changed)
        self.search_input.installEventFilter(self)
        root.addWidget(self.search_input)

        # Inline non-modal error banner
        self.error_banner = ErrorBanner(self)
        root.addWidget(self.error_banner)

        # Filtered matches list
        self.results_list = QtWidgets.QListWidget(self)
        self.results_list.setObjectName("commandPaletteList")
        self.results_list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.results_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.results_list.setAccessibleName("Matching commands and tools")
        self.results_list.currentRowChanged.connect(self._on_selection_changed)
        self.results_list.itemActivated.connect(lambda _item: self.run_selected())
        self.results_list.installEventFilter(self)
        root.addWidget(self.results_list, 1)

        # Detail preview card (Purpose, Editable Command / Usage, Safety & Undo)
        detail = QtWidgets.QFrame(self)
        detail.setObjectName("candidateCard")
        detail_layout = QtWidgets.QVBoxLayout(detail)
        detail_layout.setContentsMargins(SPACING["md"], SPACING["sm"], SPACING["md"], SPACING["sm"])
        detail_layout.setSpacing(SPACING["xs"])

        detail_head = QtWidgets.QHBoxLayout()
        detail_head.setContentsMargins(0, 0, 0, 0)
        detail_head.setSpacing(SPACING["sm"])
        self.detail_title = QtWidgets.QLabel("", detail)
        self.detail_title.setObjectName("datasetTitle")
        self.safety_badge = QtWidgets.QLabel("", detail)
        self.safety_badge.setProperty("role", "reviewBadge")
        detail_head.addWidget(self.detail_title, 1)
        detail_head.addWidget(self.safety_badge, 0, QtCore.Qt.AlignRight)
        detail_layout.addLayout(detail_head)

        self.purpose_label = QtWidgets.QLabel("", detail)
        self.purpose_label.setWordWrap(True)
        detail_layout.addWidget(self.purpose_label)

        self.usage_label = QtWidgets.QLabel("", detail)
        self.usage_label.setProperty("role", "muted")
        self.usage_label.setWordWrap(True)
        detail_layout.addWidget(self.usage_label)

        cmd_row = QtWidgets.QHBoxLayout()
        cmd_row.setContentsMargins(0, 0, 0, 0)
        cmd_row.setSpacing(SPACING["xs"])
        cmd_caption = QtWidgets.QLabel("Command:", detail)
        cmd_caption.setProperty("role", "muted")
        self.command_input = QtWidgets.QLineEdit(detail)
        self.command_input.setObjectName("commandPaletteCommand")
        self.command_input.setPlaceholderText("No console command (runs GUI action directly)")
        self.command_input.setAccessibleName("Editable command to run or copy")
        self.command_input.textChanged.connect(self._on_command_text_changed)
        self.command_input.returnPressed.connect(self.run_selected)
        self.command_input.installEventFilter(self)
        cmd_row.addWidget(cmd_caption)
        cmd_row.addWidget(self.command_input, 1)
        detail_layout.addLayout(cmd_row)

        self.undo_label = QtWidgets.QLabel("", detail)
        self.undo_label.setProperty("role", "muted")
        self.undo_label.setWordWrap(True)
        detail_layout.addWidget(self.undo_label)

        root.addWidget(detail)

        # Transient feedback bar (zero layout shift)
        self.feedback_bar = InlineFeedbackBar(self, collapse_status=True)
        root.addWidget(self.feedback_bar)

        # Action footer
        footer = QtWidgets.QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(SPACING["sm"])
        self.close_button = QtWidgets.QPushButton("Close", self)
        self.close_button.setProperty("role", "quiet")
        self.close_button.setDefault(False)
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.close)

        self.copy_button = QtWidgets.QPushButton("Copy command", self)
        self.copy_button.setDefault(False)
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self.copy_selected_command)

        self.run_button = QtWidgets.QPushButton("Run", self)
        self.run_button.setProperty("role", "primary")
        self.run_button.setDefault(False)
        self.run_button.setAutoDefault(False)
        self.run_button.clicked.connect(self.run_selected)

        footer.addWidget(self.close_button)
        footer.addStretch(1)
        footer.addWidget(self.copy_button)
        footer.addWidget(self.run_button)
        root.addLayout(footer)

        self.refresh_context()

    def _update_scene_badge(self, scene_objects: Sequence[str]) -> None:
        count = len(scene_objects)
        if count == 0:
            self.scene_badge.set_scope("No structures loaded", "scene")
        elif count == 1:
            self.scene_badge.set_scope(f"1 object loaded · {scene_objects[0]}", "object")
        else:
            self.scene_badge.set_scope(f"{count} objects loaded", "multi")

    def refresh_context(self, initial_query: str = "") -> None:
        """Refresh scene context badge, entries, and MRU ordering."""
        self._open_generation += 1
        scene_objects = _current_scene_objects()
        self._update_scene_badge(scene_objects)
        self.error_banner.clear()
        if self._custom_entries is not None:
            self._all_entries = build_palette_entries(
                catalog_entries=(),
                gui_actions=self._custom_entries,
                recent_ids=_RECENT_IDS,
                scene_objects=scene_objects,
            )
        else:
            self._all_entries = build_palette_entries(
                recent_ids=_RECENT_IDS,
                scene_objects=scene_objects,
            )
        query = str(initial_query or "")
        self.search_input.blockSignals(True)
        self.search_input.setText(query)
        self.search_input.blockSignals(False)
        self._populate_list(query)
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _on_query_changed(self, text: str) -> None:
        self.error_banner.clear()
        self._populate_list(text)

    def _populate_list(self, query: str) -> None:
        matches = filter_palette_entries(
            self._all_entries,
            query,
            recent_ids=_RECENT_IDS,
        )
        self._filtered_entries = matches
        recent_set = set(_RECENT_IDS)
        self.results_list.blockSignals(True)
        self.results_list.clear()
        if not matches:
            placeholder = QtWidgets.QListWidgetItem(
                "No matching commands or tools — try another English or Chinese keyword."
            )
            placeholder.setFlags(QtCore.Qt.NoItemFlags)
            self.results_list.addItem(placeholder)
            self.results_list.blockSignals(False)
            self._update_preview(None)
            return

        for entry in matches:
            item = QtWidgets.QListWidgetItem(
                _format_item_label(entry, entry["id"] in recent_set)
            )
            item.setData(QtCore.Qt.UserRole, entry)
            if entry.get("subtitle"):
                item.setToolTip(entry["subtitle"])
            self.results_list.addItem(item)
        self.results_list.setCurrentRow(0)
        self.results_list.blockSignals(False)
        self._update_preview(matches[0])

    def _on_selection_changed(self, row: int) -> None:
        if 0 <= row < len(self._filtered_entries):
            self._update_preview(self._filtered_entries[row])
        else:
            self._update_preview(None)

    def _set_badge_tone(self, text: str, tone: str) -> None:
        self.safety_badge.setText(text)
        if self.safety_badge.property("tone") != tone:
            self.safety_badge.setProperty("tone", tone)
            style = self.safety_badge.style()
            if style is not None:
                style.unpolish(self.safety_badge)
                style.polish(self.safety_badge)

    def _on_command_text_changed(self, _text: str) -> None:
        self.error_banner.clear()
        self._sync_command_preview()

    def _sync_command_preview(self) -> None:
        entry = self._current_entry
        if entry is None:
            return
        current_text = self.command_input.text().strip()
        default_template = str(entry.get("command_template") or "").strip()
        is_edited = bool(current_text) and current_text != default_template

        self.safety_badge.show()
        if is_edited:
            self._set_badge_tone("Custom command", "neutral")
            self.undo_label.setText(
                "Custom command — safety and undo depend on your edited arguments."
            )
        else:
            if entry["mutates"]:
                self._set_badge_tone("Modifies scene", "middle")
            else:
                self._set_badge_tone("Read-only", "good")
            undo = entry.get("undo")
            if undo:
                self.undo_label.setText(f"Undo: {undo}")
            elif not entry["mutates"]:
                self.undo_label.setText("Read-only — does not modify scene.")
            else:
                self.undo_label.setText("Modifies scene — no automatic undo.")

        can_run = callable(entry.get("action")) or bool(current_text)
        self.run_button.setEnabled(can_run)
        self.copy_button.setEnabled(bool(current_text))

    def _update_preview(self, entry: Optional[Dict[str, Any]]) -> None:
        self._current_entry = entry
        if entry is None:
            self.detail_title.setText("No selection")
            self._set_badge_tone("", "neutral")
            self.safety_badge.hide()
            self.purpose_label.setText("Adjust your search terms to find a tool, task, or command.")
            self.usage_label.setText("")
            self.command_input.blockSignals(True)
            self.command_input.setText("")
            self.command_input.blockSignals(False)
            self.command_input.setEnabled(False)
            self.undo_label.setText("")
            self.run_button.setEnabled(False)
            self.copy_button.setEnabled(False)
            return

        self.detail_title.setText(entry["title"])
        self.purpose_label.setText(entry["subtitle"] or "No description available.")
        usage = entry.get("usage") or ""
        self.usage_label.setText(f"Usage: {usage}" if usage else "")

        template = entry.get("command_template") or ""
        self.command_input.setEnabled("review_control" not in entry)
        self.command_input.blockSignals(True)
        self.command_input.setText(template)
        self.command_input.blockSignals(False)
        if "review_control" in entry:
            button, message, self._review_token = _review_state(entry)
            self.usage_label.setText(message)
            self._set_badge_tone("Review" if button else "Unavailable", "neutral")
            self.safety_badge.show()
            self.undo_label.clear()
            self.run_button.setEnabled(button is not None)
            self.copy_button.setEnabled(False)
            return
        self._sync_command_preview()

    def selected_entry(self) -> Optional[Dict[str, Any]]:
        return self._current_entry

    def _move_selection(self, delta: int) -> None:
        count = len(self._filtered_entries)
        if count <= 0:
            return
        current = self.results_list.currentRow()
        if current < 0:
            next_row = 0
        else:
            next_row = max(0, min(count - 1, current + delta))
        self.results_list.setCurrentRow(next_row)

    def copy_selected_command(self) -> str:
        """Copy the editable command text to the clipboard."""
        entry = self._current_entry
        if entry is None:
            return ""
        text = self.command_input.text().strip()
        if not text:
            return ""
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.feedback_bar.show_transient(f"Copied to clipboard: {text}")
        return text

    def run_selected(self) -> bool:
        """Execute the selected GUI action or PyMOL command safely without modal popups."""
        entry = self._current_entry
        if entry is None:
            return False
        self.error_banner.clear()

        command_text = self.command_input.text().strip()
        default_template = str(entry.get("command_template") or "").strip()
        action = entry.get("action")
        open_generation = self._open_generation

        try:
            if "review_control" in entry:
                button, reason, token = _review_state(entry)
                if button is None or token != self._review_token:
                    self._update_preview(entry)
                    self.error_banner.show_message(
                        reason if button is None else "Review context changed. Check the selected rows and retry."
                    )
                    return False
                button.click()
            elif callable(action) and (not command_text or command_text == default_template):
                action()
            elif command_text:
                if callable(self._command_runner):
                    self._command_runner(command_text)
                else:
                    _execute_checked(cmd, command_text)
            else:
                self.error_banner.show_message(
                    f"{entry['title']} has no runnable command or GUI action."
                )
                return False
        except Exception as exc:
            traceback.print_exc()
            self.error_banner.show_message(f"Failed to run {entry['title']}: {exc}")
            return False

        _record_recent(entry["id"])
        if self._open_generation == open_generation:
            self.hide()
        return True

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.KeyPress:
            key = event.key()
            if watched is self.search_input:
                if key == QtCore.Qt.Key_Down:
                    self._move_selection(1)
                    event.accept()
                    return True
                if key == QtCore.Qt.Key_Up:
                    self._move_selection(-1)
                    event.accept()
                    return True
                if key == QtCore.Qt.Key_PageDown:
                    self._move_selection(5)
                    event.accept()
                    return True
                if key == QtCore.Qt.Key_PageUp:
                    self._move_selection(-5)
                    event.accept()
                    return True
                if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                    self.run_selected()
                    event.accept()
                    return True
                if key == QtCore.Qt.Key_Escape:
                    self.close()
                    event.accept()
                    return True
            elif watched in (self.command_input, self.results_list):
                if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                    self.run_selected()
                    event.accept()
                    return True
                if key == QtCore.Qt.Key_Escape:
                    self.close()
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)


def qt_app_running() -> bool:
    """Return True when a live Qt QApplication (not QCoreApplication-only) is active."""
    if not _QT_AVAILABLE:
        return False
    try:
        app = QtWidgets.QApplication.instance()
        return isinstance(app, QtWidgets.QApplication)
    except Exception:
        return False


def install_command_palette_shortcut(callback: Optional[Callable[[], Any]] = None):
    """Install a deduplicated Ctrl+Shift+P QShortcut on the PyMOL main window."""
    if not _QT_AVAILABLE:
        return None
    try:
        window = _pymol_main_window()
        if window is None:
            return None
        existing = getattr(window, "_pp_command_palette_shortcut", None)
        if existing is not None:
            return existing
        shortcut_cls = getattr(QtWidgets, "QShortcut", None) or getattr(
            QtGui, "QShortcut", None
        )
        if shortcut_cls is None:
            return None
        shortcut = shortcut_cls(QtGui.QKeySequence("Ctrl+Shift+P"), window)
        shortcut.setContext(QtCore.Qt.ApplicationShortcut)
        target = callback if callable(callback) else show_command_palette
        shortcut.activated.connect(target)
        window._pp_command_palette_shortcut = shortcut
        return shortcut
    except Exception:
        traceback.print_exc()
        return None


def show_command_palette(parent=None, *, initial_query: str = "") -> CommandPaletteDialog:
    """Open or focus the shared modeless Command Palette dialog."""
    if not _QT_AVAILABLE:
        raise RuntimeError("Qt is not available; cannot open CommandPaletteDialog.")
    if not qt_app_running():
        raise RuntimeError(
            "A live Qt QApplication is required to open CommandPaletteDialog."
        )
    global _palette_dialog
    if not _is_widget_alive(_palette_dialog):
        _palette_dialog = CommandPaletteDialog(parent=parent or _pymol_main_window())
    _palette_dialog.refresh_context(initial_query=str(initial_query or ""))
    _palette_dialog.show()
    _palette_dialog.raise_()
    _palette_dialog.activateWindow()
    _palette_dialog.search_input.setFocus()
    return _palette_dialog


__all__ = [
    "CommandPaletteDialog",
    "build_palette_entries",
    "filter_palette_entries",
    "install_command_palette_shortcut",
    "qt_app_running",
    "show_command_palette",
]
