"""Build the annotation workspace around the existing controller callbacks."""

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.ui.icons import set_tool_icon
from pymolplugins.ui.interactions import install_wheel_guard
from pymolplugins.ui.ux_widgets import ActiveModeChipBar, InlineJumpBadge

from .qt_widgets import CollapsibleSection, ColumnPicker, qt_enum
from .review_widgets import ScoreFooter
from .panel_style import ErrorBanner, ElidedLabel, InlineFeedbackBar, StatusLabel, apply_style, card


def _row(*widgets):
    container = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    return container


def _button(text, callback, role=""):
    button = QtWidgets.QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    if role:
        button.setProperty("role", role)
    return button


def _combo(values):
    combo = QtWidgets.QComboBox()
    combo.setEditable(True)
    combo.addItems(values)
    return combo


def _scroll(content):
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    scroll.setWidget(content)
    return scroll


class _FlowLayout(QtWidgets.QLayout):
    """Wrap toolbar buttons onto additional rows in narrow docked panels."""

    def __init__(self, parent=None, spacing=4):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QtCore.QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QtCore.QSize(0, 0)
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QtCore.QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect, test_only=False):
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        spacing = self._spacing
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + spacing
            if next_x - spacing > effective.right() and line_height > 0:
                x = effective.x()
                y += line_height + spacing
                next_x = x + hint.width() + spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


def build_panel(panel):
    apply_style(panel)
    layout = QtWidgets.QVBoxLayout(panel)
    layout.setContentsMargins(12, 10, 12, 8)
    layout.setSpacing(6)
    _header(panel, layout)
    error_banner = panel.error_banner = ErrorBanner()
    panel.error_label = error_banner.label
    panel.error_label.linkActivated.connect(panel._error_link)
    panel.error_label.setAccessibleName("Structure Annotator error")
    layout.addWidget(error_banner)
    panel.main_tabs = QtWidgets.QStackedWidget()
    panel.review_tab = _review_page(panel)
    panel.source_tab = _source_page(panel)
    panel.settings_tab = _settings_page(panel)
    panel.main_tabs.addWidget(panel.review_tab)
    panel.main_tabs.addWidget(_scroll(panel.source_tab))
    panel.main_tabs.addWidget(_scroll(panel.settings_tab))
    panel.main_tabs.currentChanged.connect(panel._page_changed)
    layout.addWidget(panel.main_tabs, 1)
    panel.feedback_bar = InlineFeedbackBar(
        panel,
        cancel_text="Cancel",
        on_cancel=panel._cancel_pending_task,
    )
    panel.progress_bar = panel.feedback_bar.progress
    panel.progress_bar.setRange(0, 0)
    panel.status_label = panel.feedback_bar.status
    panel.status_label.setAccessibleName("Structure Annotator status")
    panel.cancel_task_button = panel.feedback_bar.cancel_button
    layout.addWidget(panel.feedback_bar)
    install_wheel_guard(panel.source_tab)
    install_wheel_guard(panel.settings_tab)


def _header(panel, layout):
    from pymolplugins.host.plugin import show_comparison_from_toolkit
    from pymolplugins.host.workspace import WindowModeButton

    header = QtWidgets.QHBoxLayout()
    header.setSpacing(4)
    tools = panel.header_tools = QtWidgets.QWidget()
    tools_layout = _FlowLayout(tools, spacing=4)
    panel.back_button = QtWidgets.QToolButton()
    panel.back_button.setText("Back")
    set_tool_icon(panel.back_button, "left")
    panel.back_button.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
    panel.back_button.setProperty("role", "quiet")
    panel.back_button.clicked.connect(panel._back_to_review)
    panel.back_button.hide()
    header.addWidget(panel.back_button)
    panel.active_source_label = ElidedLabel("Open data")
    panel.active_source_label.setObjectName("datasetTitle")
    panel.active_source_label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    header.addWidget(panel.active_source_label, 1)
    panel.import_button = _button("Open…", panel._show_import, "compact")
    panel.import_button.setToolTip("Open a CSV, structure folder, or saved review")
    panel.view_open_button = QtWidgets.QToolButton()
    panel.view_open_button.setText("View")
    panel.view_open_button.setProperty("role", "compact")
    panel.view_open_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    panel.view_open_button.setAccessibleName("Review view")
    panel.view_open_button.setToolTip("Choose a candidate review view")
    panel.compare_toggle = QtWidgets.QToolButton()
    panel.compare_toggle.setText("Compare")
    panel.compare_toggle.setCheckable(True)
    panel.compare_toggle.setProperty("role", "compact")
    panel.compare_toggle.setToolTip("Compare review candidates or align objects already loaded in PyMOL.")
    panel.compare_toggle.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
    compare_menu = QtWidgets.QMenu(panel.compare_toggle)
    compare_menu.addAction("Align loaded objects…", show_comparison_from_toolkit)
    compare_menu.addSeparator()
    panel.sequence_differences_action = compare_menu.addAction("Sequence differences…")
    panel.pocket_summary_action = compare_menu.addAction("Pocket changes")
    panel.pocket_reference_action = compare_menu.addAction("Pocket changes · Reference track")
    panel.pocket_reference_action.setEnabled(False)
    panel.protein_interface_action = compare_menu.addAction("Protein–protein interface changes…")
    panel.compare_toggle.setMenu(compare_menu)
    panel.more_button = QtWidgets.QToolButton()
    panel.more_button.setText("Tools")
    panel.more_button.setAccessibleName("Review tools")
    panel.more_button.setToolTip("Review tools")
    panel.more_button.setProperty("role", "compact")
    panel.more_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    menu = QtWidgets.QMenu(panel)
    menu.addSection("Review data")
    panel.history_action = menu.addAction("Recent configurations…", panel._show_configuration_history)
    menu.addAction("Continue last review", panel._continue_last_review)
    panel.export_action = QtWidgets.QAction("Export annotations…", panel)
    panel.export_action.triggered.connect(panel._export_csv)
    panel.handoff_action = menu.addAction("Export review handoff…", panel._export_review_handoff)
    menu.addAction("Compare or process structures…", panel._show_batch_processing)
    menu.addAction("Save configuration", panel._save_configuration)
    panel.reload_remote_action = menu.addAction("Reload SSH source", panel._reload_remote_data)
    panel.clear_remote_cache_action = menu.addAction("Clear local SSH cache", panel._clear_remote_cache)
    menu.aboutToShow.connect(panel._update_remote_actions)
    panel.more_button.setMenu(menu)
    panel.settings_button = _button("Setup", lambda: panel.main_tabs.setCurrentIndex(2), "compact")
    panel.settings_button.setToolTip("Set up review")
    from pymolplugins.host.wizard import show_wizard
    panel.quick_start_button = _button("Help", lambda: show_wizard("review"), "compact")
    panel.quick_start_button.setAccessibleName("Quick start")
    panel.quick_start_button.setToolTip("Open the Structure Annotator quick start")
    tools_layout.addWidget(panel.import_button)
    tools_layout.addWidget(panel.view_open_button)
    panel.align_button = _button("Align…", panel._edit_alignment, "compact")
    tools_layout.addWidget(panel.align_button)
    tools_layout.addWidget(panel.compare_toggle)
    panel.reference_track_button = _button("References…", panel._edit_reference_track, "compact")
    panel.reference_track_button.setEnabled(False)
    tools_layout.addWidget(panel.reference_track_button)
    tools_layout.addWidget(panel.more_button)
    tools_layout.addWidget(panel.settings_button)
    tools_layout.addWidget(panel.quick_start_button)
    panel.window_mode_button = WindowModeButton(panel)
    header.addWidget(panel.window_mode_button)
    layout.addLayout(header)
    layout.addWidget(tools)


def _source_page(panel):
    from .ssh_widgets import SourceLocationControls
    page = QtWidgets.QWidget()
    outer = QtWidgets.QHBoxLayout(page)
    outer.setContentsMargins(0, 4, 0, 0)
    source_card = card("sourceCard")
    source_card.setMaximumWidth(680)
    layout = QtWidgets.QVBoxLayout(source_card)
    layout.setContentsMargins(16, 20, 16, 20)
    layout.setSpacing(12)
    outer.addStretch(1)
    panel.source_location = SourceLocationControls(panel)
    panel.source_location.changed.connect(panel._source_location_changed)
    layout.addWidget(panel.source_location)
    outer.addWidget(source_card, 8, QtCore.Qt.AlignTop)
    outer.addStretch(1)
    panel.source_mode_combo = QtWidgets.QComboBox(panel)
    panel.source_mode_combo.addItem("Directory", "directory")
    panel.source_mode_combo.addItem("CSV / TSV + scores", "csv")
    panel.source_mode_combo.currentIndexChanged.connect(panel._source_mode_changed)
    panel.source_mode_combo.hide()
    panel.source_path_edit = QtWidgets.QLineEdit()
    panel.source_path_edit.setPlaceholderText("Paste a path or file link")
    panel.source_path_edit.setAccessibleName("Source path")
    panel.source_path_edit.textChanged.connect(panel._source_path_changed)
    panel.source_path_edit.editingFinished.connect(panel._source_path_edited)
    panel.source_path_edit.returnPressed.connect(panel._load_dataset)
    panel.dir_edit = panel.csv_edit = panel.source_path_edit
    panel.source_browse_button = QtWidgets.QToolButton()
    panel.source_browse_button.setText("Browse…")
    panel.source_browse_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    browse_menu = QtWidgets.QMenu(panel.source_browse_button)
    browse_menu.addAction("Score table (CSV / TSV)…", panel._browse_csv)
    browse_menu.addAction("Structure folder…", panel._browse_dir)
    panel.source_browse_button.setMenu(browse_menu)
    panel.dir_browse = panel.csv_browse = panel.source_browse_button
    path_form = QtWidgets.QFormLayout()
    path_form.setFieldGrowthPolicy(QtWidgets.QFormLayout.ExpandingFieldsGrow)
    path_form.addRow("File or folder", _row(panel.source_path_edit, panel.source_browse_button))
    panel.source_options_section = CollapsibleSection("Import options")
    options_form = QtWidgets.QFormLayout(panel.source_options_section.content)
    panel.source_type_combo = QtWidgets.QComboBox()
    for title, value in (("Detect from path", "auto"), ("Folder", "directory"), ("CSV / TSV table", "csv")):
        panel.source_type_combo.addItem(title, value)
    panel.source_type_combo.currentIndexChanged.connect(panel._source_type_changed)
    path_form.addRow("Input type", panel.source_type_combo)
    layout.addLayout(path_form)
    panel.directory_group = QtWidgets.QWidget()
    form = QtWidgets.QFormLayout(panel.directory_group)
    form.setContentsMargins(0, 0, 0, 0)
    form.setSpacing(14)
    panel.pattern_edit = QtWidgets.QLineEdit()
    panel.pattern_edit.editingFinished.connect(panel._save_ui_state)
    form.addRow("Filename pattern", panel.pattern_edit)
    annotation_options = QtWidgets.QToolButton()
    annotation_options.setText("Annotation options")
    annotation_options.setProperty("role", "compact")
    annotation_options.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    annotation_options.setMenu(panel.annotation_options_menu)
    form.addRow(annotation_options)
    options_form.addRow(panel.directory_group)
    panel.csv_group = QtWidgets.QWidget()
    form = QtWidgets.QFormLayout(panel.csv_group)
    form.setContentsMargins(0, 0, 0, 0)
    form.setSpacing(14)
    _csv_fields(panel, form)
    layout.addWidget(panel.csv_group)
    layout.addWidget(panel.source_options_section)
    footer = QtWidgets.QHBoxLayout()
    panel.scene_groups_button = _button("Use groups already in PyMOL…", panel._load_scene_groups, "quiet")
    layout.addWidget(panel.scene_groups_button, 0, QtCore.Qt.AlignLeft)
    panel.history_button = _button("Recent configurations…", panel._show_configuration_history, "quiet")
    footer.addWidget(panel.history_button)
    panel.resume_button = _button("Continue last review", panel._continue_last_review, "quiet")
    panel.resume_button.setToolTip("Restore the most recent source, view and candidate position.")
    footer.addWidget(panel.resume_button)
    footer.addStretch()
    footer.addWidget(panel.csv_preview_btn)
    panel.source_open_button = _button("Open", panel._load_dataset, "primary")
    panel.load_btn = panel.csv_load_btn = panel.source_open_button
    footer.addWidget(panel.source_open_button)
    layout.addLayout(footer)
    return page


def _csv_fields(panel, form):
    from .mapping_widgets import format_combo
    panel.csv_options_group = QtWidgets.QWidget()
    extra_form = QtWidgets.QFormLayout(panel.csv_options_group)
    extra_form.setContentsMargins(0, 0, 0, 0)
    panel.source_options_section.content.layout().addRow(panel.csv_options_group)
    panel.path_column_combo = _combo([])
    panel.path_column_combo.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
    panel.path_column_combo.setAccessibleName("Structure column")
    panel.path_column_edit = panel.path_column_combo.lineEdit()
    panel.path_column_edit.setPlaceholderText("Choose a column")
    panel.path_column_edit.setAccessibleName("Structure column")
    panel.path_column_edit.setToolTip("Choose the column containing structure file paths, such as model.pdb or model.cif, not a score column.")
    panel.id_column_edit = QtWidgets.QLineEdit()
    panel.id_column_edit.setPlaceholderText("Optional unique row identifier")
    panel.label_column_edit = QtWidgets.QLineEdit()
    panel.label_column_edit.setPlaceholderText("Optional descriptive label column")
    panel.display_columns_edit = QtWidgets.QLineEdit(panel)
    panel.display_columns_edit.hide()
    panel.header_status_label = QtWidgets.QLabel(panel)
    panel.header_status_label.setWordWrap(True)
    panel.header_status_label.setAccessibleName("Source status")
    panel.header_status_label.hide()
    panel.source_column_picker = ColumnPicker()
    panel.source_column_picker.selectionChanged.connect(panel._source_columns_selected)
    panel.score_columns_button = panel.source_column_picker
    panel.csv_columns_section = QtWidgets.QWidget()
    columns_form = QtWidgets.QFormLayout(panel.csv_columns_section)
    columns_form.setContentsMargins(0, 0, 0, 0)
    columns_form.addRow("Structure column", panel.path_column_combo)
    columns_form.addRow(panel.header_status_label)
    panel.path_column_edit.textChanged.connect(panel.header_status_label.hide)
    panel.csv_columns_section.hide()
    form.addRow(panel.csv_columns_section)
    panel.mapping_section = CollapsibleSection("File locations")
    mapping_form = QtWidgets.QFormLayout(panel.mapping_section.content)
    panel.local_mapping_group = QtWidgets.QWidget()
    local_mapping_form = QtWidgets.QFormLayout(panel.local_mapping_group)
    local_mapping_form.setContentsMargins(0, 0, 0, 0)
    mapping_form.addRow(panel.local_mapping_group)
    panel.mapping_profile_combo = _combo(["custom", "x_k"])
    panel.mapping_profile_combo.lineEdit().setReadOnly(True)
    panel.mapping_profile_combo.currentTextChanged.connect(panel._mapping_profile_changed)
    panel.mapping_edit_btn = _button("Edit profiles…", panel._edit_mapping_profiles)
    panel.target_format_combo = format_combo()
    panel.target_format_combo.currentIndexChanged.connect(panel._mapping_format_changed)
    panel.mapping_summary_label = QtWidgets.QLabel()
    panel.mapping_summary_label.setWordWrap(True)
    panel.mapping_summary_label.hide()
    panel.wsl_distribution_edit = QtWidgets.QLineEdit()
    panel.wsl_distribution_edit.setPlaceholderText("For example Debian or Ubuntu")
    panel.wsl_distribution_row = _row(QtWidgets.QLabel("WSL distribution:"), panel.wsl_distribution_edit)
    local_mapping_form.addRow("Server profile", _row(panel.mapping_profile_combo, panel.mapping_edit_btn))
    local_mapping_form.addRow("This computer", panel.target_format_combo)
    local_mapping_form.addRow(panel.wsl_distribution_row)
    extra_form.addRow(panel.mapping_section)
    advanced = CollapsibleSection("Table options")
    advanced_form = QtWidgets.QFormLayout(advanced.content)
    panel.encoding_combo = _combo(["utf-8-sig", "utf-8", "gb18030"])
    panel.delimiter_combo = _combo(["auto", "comma", "tab", "semicolon", "pipe"])
    panel.source_base_edit = QtWidgets.QLineEdit()
    panel.source_base_edit.setPlaceholderText("CSV folder")
    panel.stage_root_edit = QtWidgets.QLineEdit()
    panel.stage_alias_edit = QtWidgets.QLineEdit()
    panel.access_method_combo = QtWidgets.QComboBox()
    panel.access_method_combo.addItem("Open mapped / local files", "direct")
    panel.access_method_combo.addItem("Download through configured worker", "worker")
    panel.access_method_combo.currentIndexChanged.connect(panel._mapping_access_changed)
    panel.worker_access_group = QtWidgets.QGroupBox("Worker file transfer")
    transfer_form = QtWidgets.QFormLayout(panel.worker_access_group)
    transfer_form.addRow("Server root:", panel.stage_root_edit)
    transfer_form.addRow("Worker root alias:", panel.stage_alias_edit)
    panel.worker_access_group.hide()
    mapping_form.addRow("Base folder", panel.source_base_edit)
    local_mapping_form.addRow("File access", panel.access_method_combo)
    local_mapping_form.addRow(panel.worker_access_group)
    advanced_form.addRow("Row ID column", panel.id_column_edit)
    advanced_form.addRow("Label column", panel.label_column_edit)
    advanced_form.addRow("Encoding", panel.encoding_combo)
    advanced_form.addRow("Separator", panel.delimiter_combo)
    advanced_form.addRow(panel.score_columns_button)
    extra_form.addRow(advanced)
    panel.csv_preview_btn = _button("Preview paths…", panel._preview_csv)
    panel.csv_preview_btn.setToolTip("Check CSV paths and inspect scores before opening structures")
    panel.bundle_check_btn = _button("Check review bundle", panel._check_review_bundle)
    form.addRow(panel.bundle_check_btn)


def _quick_views(panel):
    from pymolplugins.ui.view_controls import ALL_INTERACTIONS_LABEL, ALL_INTERACTIONS_TIP, InteractionNetworkMenu

    from .review_view_presets import QUICK_VIEWS
    from .view_popup import review_color_button

    panel.quick_views = QtWidgets.QWidget(panel)
    outer = QtWidgets.QVBoxLayout(panel.quick_views)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(3)
    layout = QtWidgets.QGridLayout()
    layout.setHorizontalSpacing(4)
    layout.setVerticalSpacing(4)
    layout.setColumnStretch(0, 1)
    layout.setColumnStretch(1, 1)
    outer.addLayout(layout)
    panel.quick_view_buttons = {}
    panel.interface_radius_actions = {}
    captions = {"overview": "Overview", "interface": "Interface", "membrane": "Membrane", "mass": "MASS"}
    for index, (name, title) in enumerate(QUICK_VIEWS.items()):
        button = QtWidgets.QToolButton(panel.quick_views)
        button.setText(captions[name])
        button.setCheckable(True)
        button.setProperty("role", "view")
        button.setAccessibleName(title)
        button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        button.clicked.connect(lambda checked, key=name: panel._choose_quick_view(key, enabled=checked))
        button.setToolTip(f"{title} · Combine with other views. Click again to remove this layer.")
        layout.addWidget(button, index // 2, index % 2)
        panel.quick_view_buttons[name] = button
        if name == "interface":
            menu = QtWidgets.QMenu(button)
            for radius in ("4", "6"):
                action = menu.addAction(radius + " Å neighborhood")
                action.setCheckable(True)
                action.setChecked(radius == "4")
                action.triggered.connect(lambda _checked, value=radius: panel._choose_quick_view("interface", value))
                panel.interface_radius_actions[radius] = action
            menu.addSeparator()
            panel.all_interactions = menu.addAction(ALL_INTERACTIONS_LABEL)
            panel.all_interactions.setCheckable(True)
            panel.all_interactions.setToolTip(ALL_INTERACTIONS_TIP)
            menu.setToolTipsVisible(True)
            panel.all_interactions.triggered.connect(lambda _: panel._choose_quick_view("interface"))
            panel.network_menu = InteractionNetworkMenu(menu)
            menu.addMenu(panel.network_menu)
            panel.network_menu.changed.connect(lambda: panel._choose_quick_view("interface"))
            button.setMenu(menu)
            button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        elif name == "mass":
            menu = QtWidgets.QMenu(button)
            menu.aboutToShow.connect(lambda: panel._fill_mass_view_menu(menu))
            button.setMenu(menu)
            button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
    outer.addWidget(review_color_button(panel))
    panel.quick_views.setEnabled(False)
    return panel.quick_views


def _interface_cavity_controls(panel):
    from .view_controls import CavityControls

    controls = panel.interface_cavity_controls = CavityControls(panel, compact=True)
    panel.interface_cavity_checks = controls.checks
    panel.interface_cavity_volumes = controls.volumes
    return controls


def _review_page(panel):
    from .comparison import ComparisonBar
    from .plugin import _DatasetTableModel, _get_bg_executor
    from .qt_widgets import ScoresTable
    from .score_headers import ScoreProfileHeader
    from .view_popup import ReviewViewPopup
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    view_popup = panel.review_view_dialog = ReviewViewPopup(panel.view_open_button)
    panel.view_open_button.setMenu(view_popup)
    view_layout = view_popup.content_layout
    panel.candidate_view_scope = QtWidgets.QLabel()
    panel.candidate_view_scope.setProperty("role", "muted")
    panel.candidate_view_scope.setWordWrap(True)
    panel.candidate_view_scope.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    view_layout.addWidget(panel.candidate_view_scope)
    view_layout.addWidget(_quick_views(panel))
    panel.show_references_cb = QtWidgets.QCheckBox("Show references", view_popup.content)
    panel.show_references_cb.setChecked(True)
    panel.show_references_cb.setToolTip("Show or hide fixed and added references while keeping their alignment.")
    panel.show_references_cb.clicked.connect(panel._toggle_reference_visibility)
    view_layout.addWidget(panel.show_references_cb)
    panel.reference_follows_view_cb = QtWidgets.QCheckBox("Apply View style to references", view_popup.content)
    panel.reference_follows_view_cb.setToolTip("Apply the selected preset to each visible reference and display it as a translucent overlay.")
    view_layout.addWidget(panel.reference_follows_view_cb)
    panel.switch_focus = QtWidgets.QComboBox(view_popup.content)
    panel.switch_focus.setAccessibleName("Focus on switch")
    panel.switch_focus.setToolTip(
        "Frame the target after alignment. Interface follows the View partner and radius settings. "
        "None keeps your camera after the first candidate. Auto lets views and commands move it."
    )
    panel.switch_focus.activated.connect(panel._choose_switch_focus)
    view_popup.aboutToShow.connect(panel._fill_switch_focus)
    view_layout.addWidget(_row(QtWidgets.QLabel("Focus on switch"), panel.switch_focus))
    panel.view_align_button = _button("Align…", panel._edit_alignment, "compact")
    view_layout.addWidget(panel.view_align_button)
    panel.view_colors_button = _button("Fixed colors…", panel._edit_view_colors, "compact")
    view_layout.addWidget(panel.view_colors_button)
    view_layout.addWidget(_interface_cavity_controls(panel))
    panel.compare_bar = ComparisonBar(page)
    panel.compare_toggle.toggled.connect(panel.compare_bar.setVisible)
    panel.compare_toggle.toggled.connect(lambda _checked: panel._sync_active_mode_chips())
    panel.compare_bar.done.clicked.connect(lambda: panel.compare_toggle.setChecked(False))
    panel.compare_bar.pocket_done.clicked.connect(lambda: panel.compare_toggle.setChecked(False))
    layout.addWidget(panel.compare_bar)
    panel.quick_view_status = StatusLabel()
    panel.quick_view_status.setAccessibleName("Structure view status")
    panel.quick_view_status.setProperty("role", "muted")
    panel.quick_view_status.setWordWrap(True)
    panel.quick_view_status.hide()
    layout.addWidget(panel.quick_view_status)
    panel.reference_track_status = StatusLabel()
    panel.reference_track_status.setAccessibleName("Reference alignment status")
    panel.reference_track_status.setProperty("role", "muted")
    panel.reference_track_status.setWordWrap(True)
    panel.reference_track_status.hide()
    layout.addWidget(panel.reference_track_status)
    panel.active_mode_chips = ActiveModeChipBar(page)
    layout.addWidget(panel.active_mode_chips)
    panel.review_splitter = QtWidgets.QSplitter(qt_enum("Orientation", "Vertical"))
    panel.review_splitter.setObjectName("reviewSplitter")
    panel.review_splitter.setHandleWidth(8)
    candidates = card("candidateCard")
    candidates_layout = QtWidgets.QVBoxLayout(candidates)
    candidates_layout.setContentsMargins(10, 4, 10, 2)
    candidates_layout.setSpacing(3)
    panel.view_summary_label = ElidedLabel("Candidates")
    panel.view_summary_label.setProperty("role", "muted")
    panel.filter_button = QtWidgets.QToolButton()
    panel.filter_button.setText("Filter / sort…")
    panel.filter_button.setProperty("role", "compact")
    panel.filter_button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
    panel.filter_button.clicked.connect(panel._show_filters)
    panel.filter_menu = QtWidgets.QMenu(panel.filter_button)
    panel.filter_menu.aboutToShow.connect(panel._filter_menu_about_to_show)
    panel.filter_button.setMenu(panel.filter_menu)
    table_status = _row(panel.view_summary_label)
    table_status.layout().setSpacing(6)
    table_status.layout().setStretch(0, 1)
    panel.view_scope_label = ElidedLabel()
    panel.view_scope_label.setProperty("role", "muted")
    panel.view_scope_label.hide()
    table_status.layout().addWidget(panel.view_scope_label, 1)
    candidates_layout.addWidget(table_status)
    toolbar = _FlowLayout(spacing=4)
    panel.column_picker = ColumnPicker()
    panel.column_picker.setProperty("role", "compact")
    panel.column_picker.selectionChanged.connect(panel._columns_selected)
    panel.column_picker.setEnabled(False)
    toolbar.addWidget(panel.column_picker)
    panel.table_options_button = QtWidgets.QToolButton()
    panel.table_options_button.setText("Table options")
    panel.table_options_button.setProperty("role", "compact")
    panel.table_options_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
    panel.table_options_button.setMenu(QtWidgets.QMenu(panel.table_options_button))
    toolbar.addWidget(panel.table_options_button)
    panel.overview_button = _button("Statistics…", panel._show_overview, "compact")
    panel.overview_button.setToolTip("Candidate statistics and representative sampling")
    toolbar.addWidget(panel.overview_button)
    panel.cluster_button = _button("Cluster…", panel._show_clustering, "compact")
    panel.cluster_button.setToolTip("Cluster filtered candidates and review representatives")
    toolbar.addWidget(panel.cluster_button)
    toolbar.addWidget(panel.filter_button)
    candidates_layout.addLayout(toolbar)
    _filter_dialog(panel)
    panel.dataset_table = ScoresTable()
    panel.dataset_table.setObjectName("candidateScores")
    panel._dataset_model = _DatasetTableModel(panel.dataset_table)
    panel._dataset_model.annotationsChanged.connect(panel._queue_annotation_filter_refresh)
    header = ScoreProfileHeader(panel.dataset_table, panel._dataset_model, _get_bg_executor)
    header.setObjectName("candidateScoreHeader")
    header.filterRequested.connect(panel._change_header_filter)
    header.choicesRequested.connect(panel._set_header_filter_choices)
    header.sortRequested.connect(panel._sort_csv_header)
    panel.column_profiles_action = QtWidgets.QAction("Score distributions", panel)
    panel.column_profiles_action.setCheckable(True)
    panel.column_profiles_action.toggled.connect(header.set_profiles_visible)
    panel.column_profiles_action.setEnabled(False)
    table_menu = panel.table_options_button.menu()
    table_menu.addAction(panel.column_profiles_action)
    panel.reference_auto_align_action = table_menu.addAction("Auto-align to row reference")
    panel.reference_auto_align_action.setCheckable(True)
    panel.reference_auto_align_action.setToolTip("Fit each candidate to its row reference using Align settings")
    panel.reference_auto_align_action.triggered.connect(panel._toggle_reference_auto_align)
    table_menu.aboutToShow.connect(lambda: panel.column_profiles_action.setEnabled(header.has_profiles))
    panel.dataset_table.setHorizontalHeader(header)
    panel.dataset_table.setModel(panel._dataset_model)
    panel.dataset_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    panel.dataset_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    panel.dataset_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
    panel.dataset_table.setShowGrid(False)
    panel.dataset_table.setWordWrap(False)
    row_gutter = panel.dataset_table.verticalHeader()
    row_gutter.setObjectName("sourceRowGutter")
    row_gutter.setDefaultSectionSize(24)
    row_gutter.setDefaultAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
    row_gutter.setSectionsClickable(False)
    row_gutter.setMaximumWidth(56)
    row_gutter.hide()
    panel.dataset_table.setMinimumHeight(108)
    panel.dataset_table.horizontalHeader().setDefaultSectionSize(150)
    panel.dataset_table.horizontalHeader().setDefaultAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
    panel.dataset_table.horizontalHeader().setTextElideMode(QtCore.Qt.ElideRight)
    panel.dataset_table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
    panel.dataset_table.customContextMenuRequested.connect(panel._show_table_context_menu)
    panel.dataset_table.selectionModel().selectionChanged.connect(panel._sync_batch_selection_bar)
    panel.dataset_table.candidateClicked.connect(panel._dataset_index_clicked)
    candidates_layout.addWidget(panel.dataset_table, 1)
    panel.batch_selection_bar = QtWidgets.QFrame(candidates)
    panel.batch_selection_bar.setObjectName("contextualBatchBar")
    batch_layout = QtWidgets.QHBoxLayout(panel.batch_selection_bar)
    batch_layout.setContentsMargins(8, 3, 8, 3)
    batch_layout.setSpacing(6)
    panel.batch_selection_label = QtWidgets.QLabel("0 selected", panel.batch_selection_bar)
    panel.batch_selection_label.setObjectName("selectionCount")
    batch_layout.addWidget(panel.batch_selection_label)
    batch_layout.addStretch(1)
    panel.batch_mark_later_btn = _button("Mark later", panel._batch_mark_selected_for_later, "compact")
    panel.batch_mark_later_btn.setToolTip("Mark selected candidates for later")
    panel.batch_compare_btn = _button("Compare", panel._batch_compare_selected, "compact")
    panel.batch_compare_btn.setToolTip("Pin selected candidates in Compare mode")
    panel.batch_clear_selection_btn = _button("Clear", panel._clear_table_selection, "quiet")
    panel.batch_clear_selection_btn.setToolTip("Clear table row selection")
    for widget in (panel.batch_mark_later_btn, panel.batch_compare_btn, panel.batch_clear_selection_btn):
        batch_layout.addWidget(widget)
    panel.batch_selection_bar.hide()
    candidates_layout.addWidget(panel.batch_selection_bar)
    panel.empty_view = _row(QtWidgets.QLabel("No matches"), _button("Clear filter", panel._clear_view))
    panel.empty_view.hide()
    candidates_layout.addWidget(panel.empty_view)
    panel.review_splitter.addWidget(candidates)
    _candidate_card(panel)
    panel.review_splitter.setStretchFactor(0, 1)
    panel.review_splitter.setStretchFactor(1, 0)
    panel.review_splitter.setChildrenCollapsible(False)
    # Open with a comfortable annotation card height while allowing manual resizing.
    panel.review_splitter.setSizes([380, 180])
    layout.addWidget(panel.review_splitter, 1)
    install_score_footer(panel, page)
    scroll = QtWidgets.QScrollArea()
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setWidget(page)
    return scroll


def install_score_footer(panel, page):
    panel.score_footer = ScoreFooter(page)
    panel.score_footer.enable_copy(panel.current_title_label)
    panel.score_footer.copyRequested.connect(panel._copy_candidate_id)
    panel.score_footer.hide()
    page.layout().addWidget(panel.score_footer)


def _filter_dialog(panel):
    panel.filter_dialog = QtWidgets.QDialog(panel)
    panel.filter_dialog.setWindowTitle("Filter candidates")
    # Non-modal tool dialog so users can inspect the 3D viewport and table while filtering.
    panel.filter_dialog.setModal(False)
    panel.filter_dialog.resize(460, 250)
    form = QtWidgets.QFormLayout(panel.filter_dialog)
    form.setSizeConstraint(QtWidgets.QLayout.SetFixedSize)
    form.setContentsMargins(20, 20, 20, 20)
    form.setSpacing(12)
    panel.filter_preset_combo = QtWidgets.QComboBox()
    panel.filter_preset_combo.setAccessibleName("Filter group")
    panel.filter_preset_combo.activated.connect(panel._select_filter_preset)
    panel.filter_save_button = _button("Save group…", panel._save_filter_preset)
    panel.filter_delete_button = _button("Delete", panel._delete_filter_preset, "quiet")
    panel.filter_delete_button.setEnabled(False)
    panel.filter_group_row = _row(panel.filter_preset_combo, panel.filter_save_button, panel.filter_delete_button)
    form.addRow("Filter group", panel.filter_group_row)
    panel.filter_group_label = form.labelForField(panel.filter_group_row)
    panel.filter_mode_combo = QtWidgets.QComboBox()
    panel.filter_mode_combo.addItems(["Text search", "Column conditions"])
    panel.filter_mode_combo.currentIndexChanged.connect(panel._filter_mode_changed)
    panel.filter_edit = QtWidgets.QLineEdit()
    panel.filter_edit.setMinimumWidth(360)
    panel.filter_edit.setClearButtonEnabled(True)
    panel.filter_edit.setPlaceholderText("Find a structure or score")
    panel.filter_edit.textChanged.connect(panel._validate_filter_query_inline)
    panel.filter_edit.returnPressed.connect(panel._apply_filters)
    panel.apply_view_btn = _button("Apply filter", panel._apply_filters, "primary")
    panel.clear_view_btn = _button("Clear filter", panel._clear_filters)
    panel.sort_column_combo = _combo([""])
    panel.sort_desc_cb = QtWidgets.QCheckBox("Descending")
    form.addRow("Find by", panel.filter_mode_combo)
    form.addRow(panel.filter_edit)
    panel.filter_expression_tools = _row(
        _button("Add condition…", panel._add_filter_condition),
        _button("Group conditions", panel._group_filter_conditions),
    )
    panel.filter_expression_tools.hide()
    form.addRow(panel.filter_expression_tools)
    panel.filter_top_group_button = _button("Top per group…", panel._add_top_per_group)
    form.addRow(panel.filter_top_group_button)
    form.addRow("Sort by", panel.sort_column_combo)
    form.addRow(panel.sort_desc_cb)
    panel.filter_error_label = QtWidgets.QLabel()
    panel.filter_error_label.setProperty("role", "error")
    panel.filter_error_label.setWordWrap(True)
    panel.filter_error_label.setAccessibleName("Filter error")
    panel.filter_error_label.hide()
    form.addRow(panel.filter_error_label)
    form.addRow(_row(panel.clear_view_btn, panel.apply_view_btn))


def ensure_draft_label(panel, title_row=None):
    """Add the draft badge to new cards and cards opened before a hot reload."""
    if hasattr(panel, "draft_label"):
        return panel.draft_label
    if title_row is None:
        card_layout = panel.position_label.parentWidget().layout()
        title_row = card_layout.itemAt(0).layout()
    label = QtWidgets.QLabel()
    label.setProperty("role", "reviewBadge")
    label.setProperty("tone", "middle")
    label.setToolTip("Unsaved annotations. Reselect the same rows to resume a draft.")
    label.hide()
    title_row.insertWidget(title_row.indexOf(panel.position_label) + 1, label)
    panel.draft_label = label
    return label


def _candidate_card(panel):
    current = card("reviewCard")
    current_layout = QtWidgets.QVBoxLayout(current)
    current_layout.setContentsMargins(10, 4, 10, 0)
    current_layout.setSpacing(6)
    title_row = QtWidgets.QHBoxLayout()
    panel.current_title_label = ElidedLabel()
    panel.current_title_label.setObjectName("currentTitle")
    title_row.addWidget(panel.current_title_label, 1)
    panel.position_label = _button("", panel._choose_position, "position")
    panel.position_label.setObjectName("position")
    panel.position_label.setCursor(QtCore.Qt.PointingHandCursor)
    panel.position_label.setToolTip("Go to candidate…")
    title_row.addWidget(panel.position_label)
    ensure_draft_label(panel, title_row)
    panel.review_status_label = QtWidgets.QLabel()
    panel.review_status_label.setAccessibleName("Review state")
    panel.review_status_label.setProperty("role", "reviewBadge")
    panel.review_status_label.setProperty("tone", "middle")
    panel.review_status_label.setToolTip("Marked for later; skipped by Next unreviewed.")
    panel.review_status_label.hide()
    title_row.addWidget(panel.review_status_label)
    panel.selection_label = QtWidgets.QLabel()
    panel.selection_label.setObjectName("selectionCount")
    panel.selection_label.hide()
    title_row.addWidget(panel.selection_label)
    current_layout.addLayout(title_row)
    navigation = QtWidgets.QHBoxLayout()
    navigation.setSpacing(4)
    _navigation(panel, navigation)
    current_layout.addLayout(navigation)
    panel.quick_values_layout = QtWidgets.QVBoxLayout()
    current_layout.addLayout(panel.quick_values_layout, 1)
    panel.value_combo = QtWidgets.QComboBox()
    panel.apply_btn = _button("Annotate", panel._apply_selected_value)
    panel.manual_annotation_row = _row(panel.value_combo, panel.apply_btn)
    panel.manual_annotation_row.hide()
    current_layout.addWidget(panel.manual_annotation_row)
    panel.annotation_options_menu = _annotation_options(panel)
    panel.review_splitter.addWidget(current)
    _details_dialog(panel)


def _details_dialog(panel):
    panel.details_cb = QtWidgets.QCheckBox(panel)
    panel.details_cb.hide()
    panel.details_dialog = QtWidgets.QDialog(panel)
    panel.details_dialog.setWindowTitle("Structure details")
    panel.details_dialog.resize(700, 380)
    layout = QtWidgets.QVBoxLayout(panel.details_dialog)
    panel.metadata_table = QtWidgets.QTableWidget(0, 2)
    panel.metadata_table.setHorizontalHeaderLabels(["Field", "Value"])
    panel.metadata_table.horizontalHeader().setStretchLastSection(True)
    panel.metadata_table.setColumnWidth(0, 210)
    panel.metadata_table.setWordWrap(False)
    panel.metadata_table.setTextElideMode(QtCore.Qt.ElideMiddle)
    panel.metadata_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    layout.addWidget(panel.metadata_table)
    layout.addWidget(_button("Close", panel.details_dialog.close))
    panel.details_cb.toggled.connect(panel._show_details)
    panel.details_dialog.finished.connect(lambda: panel.details_cb.setChecked(False))


def _annotation_options(panel):
    menu = QtWidgets.QMenu(panel)
    content = QtWidgets.QWidget(menu)
    layout = QtWidgets.QVBoxLayout(content)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(3)
    for name, title in _REVIEW_OPTIONS:
        checkbox = QtWidgets.QCheckBox(title, content)
        checkbox.toggled.connect(panel._schedule_state_save)
        setattr(panel, name + "_cb", checkbox)
        layout.addWidget(checkbox)
    panel.save_on_label_click_cb.setToolTip(
        "Saves a single-choice label for one candidate when required fields are complete. Shift-click leaves a draft."
    )
    panel.auto_advance_cb.toggled.connect(lambda _checked: panel.review.refresh())
    panel.skip_annotated_cb.toggled.connect(panel._on_skip_annotated_toggled)
    options = QtWidgets.QWidgetAction(menu)
    options.setDefaultWidget(content)
    menu.addAction(options)
    menu.addSeparator()
    menu.addAction("Annotation fields…", lambda: panel.review.configure_fields())
    return menu


_REVIEW_OPTIONS = (
    ("save_on_label_click", "Save on label click"),
    ("auto_advance", "Go to the next structure after saving"),
    ("skip_annotated", "Skip annotated structures when opening a folder"),
)


def _antibody_settings(panel, layout):
    title = "Highlight antibody CDRs (IMGT)"
    checkbox = panel.antibody_cdrs_cb = QtWidgets.QCheckBox(title)
    checkbox.toggled.connect(panel._schedule_state_save)
    checkbox.toggled.connect(lambda _checked: panel.review.refresh())
    layout.addWidget(checkbox)
    menu = panel.more_button.menu()
    menu.addSeparator()
    action = panel.antibody_cdrs_action = menu.addAction(title)
    action.setCheckable(True)
    action.toggled.connect(checkbox.setChecked)
    checkbox.toggled.connect(action.setChecked)
    panel._imgt_numbering_action = menu.addAction("IMGT numbering…", panel._show_imgt_numbering)
    panel._imgt_numbering_action.setEnabled(False)


def _settings_page(panel):
    page = QtWidgets.QWidget()
    outer = QtWidgets.QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    content = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(content)
    layout.setContentsMargins(10, 6, 10, 6)
    layout.setSpacing(12)
    outer.addWidget(_scroll(content), 1)

    panel.label_edit = QtWidgets.QLineEdit()
    panel.label_edit.editingFinished.connect(panel._on_label_changed)
    panel.values_edit = QtWidgets.QLineEdit()
    panel.values_edit.editingFinished.connect(panel._rebuild_value_controls)
    panel.label_edit.hide()
    panel.values_edit.hide()
    behavior = QtWidgets.QGroupBox("Review behavior and fields")
    behavior_layout = QtWidgets.QVBoxLayout(behavior)
    behavior_layout.addWidget(_settings_actions(
        _button("Annotation fields…", lambda: panel.review.configure_fields(), "compact"),
        _button("Score rules…", lambda: panel.review.scores.configure(), "compact"),
        _button("Review steps…", panel._edit_review_steps, "compact"),
    ))
    for name, title in _REVIEW_OPTIONS:
        original = getattr(panel, name + "_cb")
        checkbox = QtWidgets.QCheckBox(title)
        checkbox.setToolTip(original.toolTip())
        checkbox.setChecked(original.isChecked())
        checkbox.toggled.connect(original.setChecked)
        original.toggled.connect(checkbox.setChecked)
        behavior_layout.addWidget(checkbox)
    _antibody_settings(panel, behavior_layout)
    layout.addWidget(behavior)

    _command_settings(panel)
    commands = QtWidgets.QGroupBox("Commands")
    commands_layout = QtWidgets.QVBoxLayout(commands)
    panel.saved_commands_button = _button("Saved commands…", lambda: _show_command_settings(panel, 0), "compact")
    panel.run_command_button = _button("Run command once…", lambda: _show_command_settings(panel, 1), "compact")
    commands_layout.addWidget(_settings_actions(panel.saved_commands_button, panel.run_command_button))
    layout.addWidget(commands)
    _loading_settings(panel, layout)
    layout.addStretch()
    panel.settings_save_btn = _button("Save configuration", panel._save_configuration, "primary")
    outer.addWidget(panel.settings_save_btn, 0, QtCore.Qt.AlignRight)
    return page


def _settings_actions(*buttons):
    row = _row(*buttons)
    row.layout().addStretch()
    return row


def _show_command_settings(panel, index):
    panel.command_tabs.setCurrentIndex(index)
    panel.command_settings_dialog.setWindowTitle("Run a command on current candidate" if index else "Saved review commands")
    panel.command_settings_dialog.show()
    panel.command_settings_dialog.raise_()


def _command_settings(panel):
    dialog = panel.command_settings_dialog = QtWidgets.QDialog(panel)
    dialog.setWindowTitle("Review commands")
    dialog.resize(580, 490)
    layout = QtWidgets.QVBoxLayout(dialog)
    panel.command_tabs = QtWidgets.QStackedWidget(dialog)
    layout.addWidget(panel.command_tabs)
    saved = QtWidgets.QWidget()
    panel.command_tabs.addWidget(_scroll(saved))
    command_layout = QtWidgets.QVBoxLayout(saved)
    command_layout.addWidget(_button("Review steps…", panel._edit_review_steps))
    command_layout.addWidget(QtWidgets.QLabel("When a structure opens"))
    panel.step_cmd_edit = QtWidgets.QPlainTextEdit()
    panel.step_cmd_edit.setObjectName("commandEditor")
    panel.step_cmd_edit.setPlaceholderText("For example: show cartoon, {object}")
    panel.step_cmd_edit.setMinimumHeight(90)
    panel.step_cmd_edit.setMaximumHeight(150)
    panel.step_cmd_edit.textChanged.connect(panel._commands_edited)
    command_layout.addWidget(panel.step_cmd_edit)
    panel.command_history_btn = _button("Recent commands…", panel._show_command_history, "quiet")
    from .ai_widgets import show_ai_commands
    panel.ai_commands_button = _button("AI command drafts…", lambda: show_ai_commands(panel))
    panel.ai_commands_button.setToolTip("Generate editable drafts using the selected AI connection")
    panel.command_presets_button = _button("View recipes…", lambda: show_ai_commands(panel, preset=True))
    command_layout.addWidget(_row(panel.command_presets_button, panel.ai_commands_button, panel.command_history_btn))
    panel.values_box = QtWidgets.QGroupBox("After saving a label")
    panel.values_layout = QtWidgets.QVBoxLayout(panel.values_box)
    command_layout.addWidget(panel.values_box)
    panel.command_draft_label = StatusLabel()
    panel.command_draft_label.setAccessibleName("Command draft status")
    panel.command_draft_label.setProperty("role", "muted")
    panel.command_draft_label.setWordWrap(True)
    panel.commands_apply_btn = _button("Save commands", panel._apply_commands, "primary")
    panel.commands_view_btn = _button("Save and reload…", panel._apply_commands_and_view)
    command_layout.addWidget(panel.command_draft_label)
    command_layout.addWidget(_row(panel.commands_apply_btn, panel.commands_view_btn))
    command_layout.addStretch(1)

    live = QtWidgets.QWidget()
    panel.command_tabs.addWidget(live)
    live_layout = QtWidgets.QVBoxLayout(live)
    panel.live_step_cmd_edit = QtWidgets.QPlainTextEdit()
    panel.live_step_cmd_edit.setObjectName("liveCommandEditor")
    panel.live_step_cmd_edit.setAccessibleName("Live session On-open command draft")
    panel.live_step_cmd_edit.setPlaceholderText("For example: show sticks, {object}")
    panel.live_step_cmd_edit.setMinimumHeight(90)
    panel.live_step_cmd_edit.setMaximumHeight(170)
    panel.live_step_cmd_edit.textChanged.connect(panel._live_commands_edited)
    live_layout.addWidget(panel.live_step_cmd_edit)
    panel.live_command_status_label = StatusLabel()
    panel.live_command_status_label.setAccessibleName("Live command status")
    panel.live_command_status_label.setProperty("role", "muted")
    panel.live_command_status_label.setWordWrap(True)
    live_layout.addWidget(panel.live_command_status_label)
    panel.live_preview_btn = _button(
        "Preview on current candidate", panel._preview_live_commands, "primary"
    )
    panel.live_reset_btn = _button("Reset draft from saved commands", panel._reset_live_commands_draft, "quiet")
    live_layout.addWidget(_row(panel.live_reset_btn, panel.live_preview_btn))
    live_layout.addStretch(1)
    layout.addWidget(_button("Close", dialog.close))


def _loading_settings(panel, layout):
    section = CollapsibleSection("Loading and preloading")
    form = QtWidgets.QFormLayout(section.content)
    choices = {
        "keep_previous_cb": "Keep previous structures visible in the session",
        "prefer_gz_cb": "Prefer compressed structures when both versions exist",
        "preload_enabled_cb": "Preload upcoming structures",
        "bg_decompress_cb": "Prepare compressed structures in the background",
        "cache_enabled_cb": "Cache remote and compressed structures locally",
    }
    for name, title in choices.items():
        checkbox = QtWidgets.QCheckBox(title)
        checkbox.stateChanged.connect(panel._schedule_state_save)
        setattr(panel, name, checkbox)
        form.addRow(checkbox)
    panel.preload_ahead_spin = QtWidgets.QSpinBox()
    panel.preload_ahead_spin.setRange(0, 20)
    panel.preload_ahead_spin.valueChanged.connect(panel._schedule_state_save)
    panel.preload_interval_spin = QtWidgets.QSpinBox()
    panel.preload_interval_spin.setRange(50, 5000)
    panel.preload_interval_spin.setSuffix(" ms")
    panel.preload_interval_spin.valueChanged.connect(panel._schedule_state_save)
    form.addRow("Structures ahead:", panel.preload_ahead_spin)
    form.addRow("Preload interval:", panel.preload_interval_spin)
    layout.addWidget(section)


def _navigation(panel, layout):
    panel.prev_btn = QtWidgets.QToolButton()
    panel.next_btn = QtWidgets.QToolButton()
    set_tool_icon(panel.prev_btn, "left")
    set_tool_icon(panel.next_btn, "right")
    panel.prev_btn.clicked.connect(panel._prev)
    panel.next_btn.clicked.connect(panel._next)
    panel.prev_btn.setAccessibleName("Previous structure")
    panel.next_btn.setAccessibleName("Next structure")
    panel.reload_btn = _button("Reload", panel._reload)
    panel.prev_btn.setToolTip("Previous structure (← or Alt+←)")
    panel.next_btn.setToolTip("Next structure (→ or Alt+→)")
    panel.goto_spin = QtWidgets.QSpinBox()
    panel.goto_spin.setRange(1, 1)
    panel.goto_btn = _button("Go", panel._goto)
    for widget in (panel.reload_btn, panel.goto_spin, panel.goto_btn):
        widget.setParent(panel)
        widget.hide()
    menu = panel.more_button.menu()
    menu.addSection("Current candidate")
    menu.addAction("Run command once…", lambda: _show_command_settings(panel, 1))
    panel.group_candidates_action = menu.addAction("Group candidate and created objects")
    panel.group_candidates_action.setCheckable(True)
    from .plugin import STATE, sa_group_candidate
    panel.group_candidates_action.setChecked(STATE.group_candidates)
    panel.group_candidates_action.toggled.connect(sa_group_candidate)
    menu.addSeparator()
    panel.undo_action = menu.addAction("Undo last save", panel._undo)
    panel.next_unann_action = menu.addAction("Next unreviewed", panel._next_unannotated)
    panel.next_later_action = menu.addAction("Next marked for later (Alt+Shift+L)", panel._next_marked_for_later)
    panel.mark_later_action = menu.addAction("Mark current for later", panel._mark_current_for_later)
    panel.clear_later_action = menu.addAction("Clear later mark", panel._clear_current_review_status)
    menu.addAction("Go to candidate…", panel._choose_position)
    menu.addAction("Reload structure", panel._reload)
    menu.addSeparator()
    menu.addAction("Score rules…", lambda: panel.review.scores.configure())
    menu.addAction("Review steps…", panel._edit_review_steps)
    menu.addSeparator()
    panel.shortcuts_action = menu.addAction("Keyboard shortcuts… (?)", panel._show_shortcut_cheatsheet)
    panel.list_columns_menu = panel.table_options_button.menu()
    panel.list_columns_menu.addSeparator()
    panel.list_columns_menu.addAction("Row details…", lambda: panel.details_cb.setChecked(True))
    panel.list_columns_menu.addAction(panel.export_action)
    panel.list_columns_menu.addSeparator()
    for name, title in (("show_source_row", "Source row numbers"), ("show_file_status", "File status")):
        action = panel.list_columns_menu.addAction(title)
        action.setCheckable(True)
        action.toggled.connect(panel._display_source_columns)
        action.toggled.connect(panel._schedule_state_save)
        setattr(panel, name + "_action", action)
    panel.undo_btn = _button("Undo", panel.undo_action.trigger, "compact")
    panel.next_unann_btn = _button("Next unreviewed", panel.next_unann_action.trigger, "compact")
    panel.next_unann_btn.setToolTip("Next unreviewed (Alt+U). Skip candidates marked for later.")
    panel.mark_later_btn = _button("Mark for later", panel._toggle_current_review_status, "compact")
    panel.mark_later_btn.setCheckable(True)
    panel.mark_later_btn.setProperty("role", "laterToggle")
    for widget in (panel.next_unann_btn, panel.mark_later_btn, panel.undo_btn):
        layout.addWidget(widget)
    layout.addStretch()
    panel.position_jump_badge = InlineJumpBadge(panel)
    panel.position_jump_badge.setMaximumWidth(84)
    panel.position_jump_badge.jumpRequested.connect(panel._jump_to_candidate_position)
    for widget in (panel.prev_btn, panel.next_btn):
        widget.setProperty("role", "icon")
        widget.setFixedSize(34, 34)
    layout.addWidget(panel.prev_btn)
    layout.addWidget(panel.position_jump_badge)
    layout.addWidget(panel.next_btn)
