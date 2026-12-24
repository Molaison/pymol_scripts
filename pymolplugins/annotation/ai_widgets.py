"""Command drafts, saved presets, and explicitly confirmed application."""

import json
import os
from pathlib import Path, PureWindowsPath
import sys
from urllib.parse import urlsplit

from pymol import cmd
from pymol.Qt import QtCore, QtWidgets

from pymolplugins.core.diagnostics import record_error
from pymolplugins.ui.interactions import confirm_destructive

from .ai_commands import build_prompt, output_schema, parse_draft
from .command_templates import CORE_VIEW_PRESETS, VIEW_PRESETS, viewing_preset
from .panel_style import workspace_style
from .view_controls import ViewLayers
from ..host.workspace import window_settings
from ..remote.client import _strict_json_loads


_SESSION_API_KEY = ""


def custom_provider_process():
    executable = Path(sys.executable)
    if os.name == "nt" and executable.name.lower() == "pythonw.exe":
        executable = executable.with_name("python.exe")
    if not executable.is_file():
        raise ValueError("Cannot find the Python interpreter beside PyMOL")
    return str(executable), [str(Path(__file__).resolve().parents[1] / "remote" / "ai_provider.py")]


def connection_settings():
    settings = window_settings()
    settings.beginGroup("ai_commands")
    default_mode = "codex" if os.name == "nt" else "custom"
    connection = {name: str(settings.value(name, default)) for name, default in
                  (("mode", default_mode), ("base_url", ""), ("model", ""), ("api", "responses"))}
    if os.name != "nt" and connection["mode"] == "codex":
        connection["mode"] = default_mode
    key = _SESSION_API_KEY
    protected = settings.value("protected_key", "") if os.name == "nt" else ""
    if protected:
        from pymolplugins.remote.ai_provider import unprotect_api_key
        key = unprotect_api_key(str(protected))
    connection["api_key"] = key
    return connection


class AIConnectionDialog(QtWidgets.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("AI connection")
        self.setStyleSheet(workspace_style())
        self.process = None
        self.saved = False
        self.connection = connection_settings()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSizeConstraint(QtWidgets.QLayout.SetFixedSize)
        self.mode = QtWidgets.QComboBox()
        if os.name == "nt":
            self.mode.addItem("Codex (Debian WSL)", "codex")
        self.mode.addItem("Custom API", "custom")
        self.mode.setCurrentIndex(self.mode.findData(self.connection["mode"]))
        layout.addWidget(self.mode)
        self.custom = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.custom)
        form.setContentsMargins(0, 0, 0, 0)
        self.base_url = QtWidgets.QLineEdit(self.connection["base_url"])
        self.base_url.setMinimumWidth(330)
        self.base_url.setPlaceholderText("https://api.example.org/v1")
        self.api = QtWidgets.QComboBox()
        self.api.addItem("Responses", "responses")
        self.api.addItem("Chat Completions", "chat_completions")
        self.api.setCurrentIndex(self.api.findData(self.connection["api"]))
        self.key = QtWidgets.QLineEdit(self.connection["api_key"])
        self.key.setEchoMode(QtWidgets.QLineEdit.Password)
        self.key.setAccessibleName("API key")
        self.key_notice = QtWidgets.QLabel("API URL changed. Key cleared. Re-enter the key for this URL.")
        self.key_notice.setWordWrap(True)
        self.key_notice.setProperty("role", "muted")
        self.key_notice.hide()
        self.base_url.textEdited.connect(self._clear_key_for_url)
        self.key.textEdited.connect(self.key_notice.hide)
        self.remember = QtWidgets.QCheckBox("Remember key on this computer")
        self.remember.setVisible(os.name == "nt")
        settings = window_settings()
        self.remember.setChecked(os.name == "nt" and bool(settings.value("ai_commands/protected_key", "")))
        self.remember.setToolTip("Encrypted for your Windows account. Otherwise kept only until PyMOL exits.")
        self.model = QtWidgets.QComboBox()
        self.model.setEditable(True)
        self.model.addItem(self.connection["model"])
        self.model.lineEdit().setPlaceholderText("Model ID")
        model_row = QtWidgets.QHBoxLayout()
        model_row.addWidget(self.model, 1)
        self.models_button = QtWidgets.QPushButton("Refresh")
        self.models_button.setAutoDefault(False)
        self.models_button.clicked.connect(self.load_models)
        model_row.addWidget(self.models_button)
        form.addRow("API URL", self.base_url)
        form.addRow("API format", self.api)
        form.addRow("API key", self.key)
        form.addRow(self.key_notice)
        form.addRow(self.remember)
        form.addRow("Model", model_row)
        layout.addWidget(self.custom)
        self.custom.setVisible(self.mode.currentData() == "custom")
        self.mode.currentIndexChanged.connect(lambda: self.custom.setVisible(self.mode.currentData() == "custom"))
        self.error = QtWidgets.QLabel()
        self.error.setWordWrap(True)
        self.error.setProperty("role", "error")
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _clear_key_for_url(self):
        if self.key.text():
            self.key.clear()
            self.key_notice.show()

    def values(self):
        return {"mode": self.mode.currentData(), "base_url": self.base_url.text().strip(),
                "api": self.api.currentData(), "model": self.model.currentText().strip(),
                "api_key": self.key.text().strip()}

    def show_error(self, message):
        record_error("AI configuration failed", error=message)
        self.error.setText(str(message))
        self.error.show()

    def load_models(self):
        if self.process is not None:
            return
        self.error.hide()
        process = self.process = QtCore.QProcess(self)
        connection = self.values()
        process.started.connect(lambda: process.write((json.dumps({"action": "models", "connection": connection}) + "\n").encode()))
        process.finished.connect(lambda code, _status: self.models_finished(process, code))
        process.errorOccurred.connect(lambda error: self.models_finished(process, -1)
                                     if error == QtCore.QProcess.FailedToStart else None)
        self.models_button.setEnabled(False)
        try:
            program, arguments = custom_provider_process()
            process.start(program, arguments)
        except Exception as exc:
            self.models_finished(process, -1)
            self.show_error(exc)

    def models_finished(self, process, code):
        if process is not self.process:
            process.deleteLater()
            return
        self.process = None
        self.models_button.setEnabled(True)
        try:
            if code != 0:
                raise ValueError("Cannot read models from this API")
            result = _strict_json_loads(bytes(process.readAllStandardOutput()).decode())
            if not result.get("ok"):
                raise ValueError(result.get("error", "Cannot read model list"))
            chosen = self.model.currentText()
            self.model.clear()
            self.model.addItems(result["models"])
            self.model.setCurrentText(chosen)
        except Exception as exc:
            self.show_error(exc)
        process.deleteLater()

    def save(self):
        global _SESSION_API_KEY
        try:
            connection = self.values()
            if connection["mode"] == "custom":
                url = urlsplit(connection["base_url"])
                if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                    raise ValueError("Enter an HTTP(S) API URL without credentials or query parameters")
                if not connection["model"]:
                    raise ValueError("Choose or enter a model ID")
                if not connection["api_key"]:
                    raise ValueError("Enter an API key")
            protected = ""
            if self.remember.isChecked() and connection["api_key"]:
                from pymolplugins.remote.ai_provider import protect_api_key
                protected = protect_api_key(connection["api_key"])
            settings = window_settings()
            settings.beginGroup("ai_commands")
            for name in ("mode", "base_url", "api", "model"):
                settings.setValue(name, connection[name])
            settings.setValue("protected_key", protected)
            settings.sync()
            if settings.status() != QtCore.QSettings.NoError:
                raise OSError("Cannot save AI connection settings")
            _SESSION_API_KEY = connection["api_key"]
            self.saved = True
            self.accept()
        except Exception as exc:
            self.show_error(exc)

    def done(self, result):
        if self.process is not None:
            self.process.write(b"cancel\n")
            self.process.closeWriteChannel()
        super().done(result)


def provider_process():
    """Return a launch path for the interpreter that actually owns the file."""
    script = Path(__file__).resolve().parents[1] / "remote" / "ai_provider.py"
    if os.name != "nt":
        return sys.executable, [str(script)]
    path = PureWindowsPath(script)
    if path.drive.lower() in {r"\\wsl.localhost\debian", r"\\wsl$\debian"}:
        linux_path = "/" + "/".join(path.parts[1:])
    elif len(path.drive) == 2 and path.drive[1] == ":":
        linux_path = "/mnt/" + path.drive[0].lower() + "/" + "/".join(path.parts[1:])
    else:
        raise ValueError("AI helper must be installed on a Windows drive or Debian WSL path")
    return "wsl.exe", ["--distribution", "Debian", "--exec", "python3", linux_path]


def command_editors(panel):
    return {"on_open": panel.step_cmd_edit,
            **{"after_label/" + value: edit for value, edit in panel._bucket_inputs.items()}}


def current_context(panel):
    from . import plugin
    state = plugin.STATE
    entry = state.current_entry()
    objects = {item["name"]: state.step_context[item["name"]]
               for item in plugin._configured_steps() if item["type"] == "object"
               and item["name"] != "candidate" and item["name"] in state.step_context}
    return {"object": state.current_object, "selection": state.current_object,
            "index": str(state.index), "count": str(len(state.files)),
            "file": state.current_file(),
            "entry_id": state.current_entry_id(),
            "row_number": str(entry.row_number or "") if entry else "",
            "label": plugin._annotation_fields()[0]["name"],
            "reference_object": getattr(panel, "_reference_object", ""),
            "review_objects": objects}


def _trigger_label(key):
    return "On open" if key == "on_open" else "After saving label: " + key[12:]


def _draft_disclosure(layout, key, text):
    section = QtWidgets.QFrame()
    section_layout = QtWidgets.QVBoxLayout(section)
    section_layout.setContentsMargins(0, 0, 0, 0)
    section_layout.setSpacing(4)
    toggle = QtWidgets.QToolButton()
    toggle.setText(_trigger_label(key))
    toggle.setCheckable(True)
    toggle.setChecked(True)
    toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
    toggle.setArrowType(QtCore.Qt.DownArrow)
    edit = QtWidgets.QPlainTextEdit(text)
    edit.setObjectName("commandEditor")
    toggle.toggled.connect(edit.setVisible)
    toggle.toggled.connect(lambda visible: toggle.setArrowType(
        QtCore.Qt.DownArrow if visible else QtCore.Qt.RightArrow))
    section_layout.addWidget(toggle)
    section_layout.addWidget(edit)
    layout.addWidget(section)
    return {"frame": section, "toggle": toggle, "editor": edit}


_GENERATION_TIMEOUT_S = 135


class AICommandDialog(QtWidgets.QDialog):
    def __init__(self, panel, preset=False):
        super().__init__(panel)
        self.panel = panel
        self.process = None
        self.response = None
        self.request_steps = {}
        self.preview_editors = {}
        self.preview_sections = {}
        self.draft_context = None
        self.draft_steps = {}
        self.open_context = current_context(panel)
        self.setWindowTitle("Command drafts")
        self.preset_only = preset
        self.setStyleSheet(workspace_style())
        self.resize(720, 700)
        self.setMinimumSize(520, 480)
        self._build()
        self.deadline = QtCore.QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(lambda: self.cancel("Timed out — editors unchanged"))
        self.elapsed = QtCore.QElapsedTimer()
        self.status_timer = QtCore.QTimer(self)
        self.status_timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.status_timer.timeout.connect(self._generation_status)

    def _build(self):
        layout = QtWidgets.QVBoxLayout(self)
        presets = QtWidgets.QHBoxLayout()
        self.preset_combo = QtWidgets.QComboBox()
        self.preset_combo.addItem("Choose a structure view…", "")
        for key in CORE_VIEW_PRESETS:
            self.preset_combo.addItem(VIEW_PRESETS[key], key)
        self.preset_combo.insertSeparator(self.preset_combo.count())
        for key, title in VIEW_PRESETS.items():
            if key not in CORE_VIEW_PRESETS:
                self.preset_combo.addItem(title, key)
        self.saved_presets = json.loads(str(window_settings().value("command_presets", "{}")))
        for name in sorted(self.saved_presets):
            self.preset_combo.addItem("Saved · " + name, "saved:" + name)
        self.preset_button = QtWidgets.QPushButton("Use view")
        self.preset_button.setAutoDefault(False)
        self.preset_button.clicked.connect(self.use_preset)
        presets.addWidget(self.preset_combo, 1)
        presets.addWidget(self.preset_button)
        self.discard_button = QtWidgets.QPushButton("Discard draft…")
        self.discard_button.setAutoDefault(False)
        self.discard_button.setEnabled(False)
        self.discard_button.clicked.connect(self.discard_draft)
        presets.addWidget(self.discard_button)
        layout.addLayout(presets)
        self.reference_row = QtWidgets.QWidget()
        reference_layout = QtWidgets.QHBoxLayout(self.reference_row)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_layout.addWidget(QtWidgets.QLabel("Fixed reference"))
        self.reference_combo = QtWidgets.QComboBox()
        self.reference_combo.addItem("Choose a fixed Review steps object…", "")
        from . import plugin
        loaded = self.open_context["review_objects"]
        for item in plugin._configured_steps():
            if item["type"] == "object" and item.get("fixed") and item["name"] in loaded:
                self.reference_combo.addItem(item["name"], item["name"])
        reference_layout.addWidget(self.reference_combo, 1)
        layout.addWidget(self.reference_row)
        self.reference_row.hide()
        self.chain_row = QtWidgets.QWidget()
        chain_layout = QtWidgets.QFormLayout(self.chain_row)
        chain_layout.setContentsMargins(0, 0, 0, 0)
        self.target_chain_combo = QtWidgets.QComboBox()
        self.binder_chain_combo = QtWidgets.QComboBox()
        self.reference_chain_combo = QtWidgets.QComboBox()
        self.chain_layout = chain_layout
        chain_layout.addRow("Target chain", self.target_chain_combo)
        chain_layout.addRow("Binder chain", self.binder_chain_combo)
        chain_layout.addRow("Reference chain", self.reference_chain_combo)
        layout.addWidget(self.chain_row)
        self.interface_row = QtWidgets.QWidget()
        interface_layout = QtWidgets.QFormLayout(self.interface_row)
        interface_layout.setContentsMargins(0, 0, 0, 0)
        self.interface_mode = QtWidgets.QComboBox()
        for label, key in (("Auto", "auto"), ("Protein–protein", "protein"), ("Protein–ligand", "ligand")):
            self.interface_mode.addItem(label, key)
        self.contact_radius = QtWidgets.QComboBox()
        for radius in ("4", "6"):
            self.contact_radius.addItem(radius + " Å", radius)
        self.sidechain_scope = QtWidgets.QComboBox()
        self.sidechain_scope.addItem("All nearby residues", "nearby")
        self.sidechain_scope.addItem("Residues with detected interactions", "interacting")
        interface_layout.addRow("Interface partners", self.interface_mode)
        interface_layout.addRow("Neighborhood", self.contact_radius)
        interface_layout.addRow("Sidechains", self.sidechain_scope)
        layout.addWidget(self.interface_row)
        self.view_layers = ViewLayers(self)
        layout.addWidget(self.view_layers)
        self._fill_chains(self.target_chain_combo, self.open_context["object"])
        self._fill_chains(self.binder_chain_combo, self.open_context["object"])
        self.reference_combo.currentIndexChanged.connect(self._reference_chains)
        self.preset_combo.currentIndexChanged.connect(self._preset_fields)
        self._reference_chains()
        self._preset_fields()
        self.triggers = QtWidgets.QListWidget()
        self.triggers.setMaximumHeight(110)
        for key in command_editors(self.panel):
            title = "When a structure opens" if key == "on_open" else "After saving label: " + key[12:]
            item = QtWidgets.QListWidgetItem(title, self.triggers)
            item.setData(QtCore.Qt.UserRole, key)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if key == "on_open" else QtCore.Qt.Unchecked)
        layout.addWidget(self.triggers)
        self.generation_toggle = QtWidgets.QPushButton("Show AI generation options")
        self.generation_toggle.setCheckable(True)
        self.generation_toggle.setAutoDefault(False)
        self.generation_toggle.setVisible(self.preset_only)
        self.generation_toggle.toggled.connect(self._toggle_generation)
        layout.addWidget(self.generation_toggle)
        self.generation_controls = QtWidgets.QWidget()
        generation_layout = QtWidgets.QVBoxLayout(self.generation_controls)
        generation_layout.setContentsMargins(0, 0, 0, 0)
        connection_row = QtWidgets.QHBoxLayout()
        self.connection_label = QtWidgets.QLabel()
        self.connection_label.setTextFormat(QtCore.Qt.PlainText)
        self.connection_button = QtWidgets.QPushButton("AI settings…")
        self.connection_button.setAutoDefault(False)
        self.connection_button.clicked.connect(self.configure_connection)
        connection_row.addWidget(self.connection_label, 1)
        connection_row.addWidget(self.connection_button)
        generation_layout.addLayout(connection_row)
        self.refresh_connection()
        self.request_edit = QtWidgets.QPlainTextEdit()
        self.request_edit.setPlaceholderText("Example: On open show cartoon, color chains, and zoom. After Keep, color the candidate cyan.")
        self.request_edit.setMaximumHeight(100)
        self.request_edit.textChanged.connect(self._update_discard_button)
        generation_layout.addWidget(self.request_edit)
        buttons = QtWidgets.QHBoxLayout()
        self.generate_button = QtWidgets.QPushButton("Generate draft")
        self.generate_button.setProperty("role", "primary")
        self.generate_button.clicked.connect(self.generate)
        self.cancel_button = QtWidgets.QPushButton("Cancel generation")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(lambda: self.cancel())
        buttons.addWidget(self.generate_button)
        buttons.addWidget(self.cancel_button)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Generating command draft")
        self.progress.hide()
        buttons.addWidget(self.progress, 1)
        buttons.addStretch()
        generation_layout.addLayout(buttons)
        layout.addWidget(self.generation_controls)
        self.generation_controls.setVisible(not self.preset_only)
        self.status = QtWidgets.QLabel()
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.previews = QtWidgets.QScrollArea()
        self.previews.setWidgetResizable(True)
        self.previews.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.preview_content = QtWidgets.QWidget()
        self.preview_layout = QtWidgets.QVBoxLayout(self.preview_content)
        self.preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_layout.setSpacing(6)
        self.previews.setWidget(self.preview_content)
        layout.addWidget(self.previews, 1)
        footer = QtWidgets.QHBoxLayout()
        self.insert_button = QtWidgets.QPushButton("Insert draft…")
        self.insert_button.setToolTip("Replace selected command drafts only. Use Save commands in Saved review commands when ready.")
        self.insert_button.setEnabled(False)
        self.insert_button.clicked.connect(self.insert)
        self.apply_view_button = QtWidgets.QPushButton("Apply and view…")
        self.apply_view_button.setEnabled(False)
        self.apply_view_button.clicked.connect(lambda: self.insert(execute=True))
        self.save_preset_button = QtWidgets.QPushButton("Save preset…")
        self.save_preset_button.clicked.connect(self.save_preset)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.reject)
        footer.addWidget(self.insert_button)
        footer.addWidget(self.apply_view_button)
        footer.addWidget(self.save_preset_button)
        footer.addWidget(close)
        layout.addLayout(footer)

    def _toggle_generation(self, visible):
        self.generation_controls.setVisible(visible)
        self.generation_toggle.setText("Hide AI generation options" if visible
                                       else "Show AI generation options")

    def refresh_connection(self):
        connection = connection_settings()
        self.connection_label.setText("Codex (Debian WSL)" if connection["mode"] == "codex"
                                      else connection["model"] or "Custom API")
        self.connection_label.setToolTip(connection["base_url"] if connection["mode"] == "custom"
                                        else "Use the provider and model from your existing Codex configuration")

    def _fill_chains(self, combo, object_name):
        combo.clear()
        combo.addItem("Choose a chain…", None)
        if object_name:
            for chain in cmd.get_chains("(%s) and polymer.protein" % object_name):
                combo.addItem(chain or "(blank)", chain)

    def _reference_chains(self):
        objects = current_context(self.panel)["review_objects"]
        self._fill_chains(self.reference_chain_combo, objects.get(self.reference_combo.currentData(), ""))

    def _preset_fields(self):
        name = str(self.preset_combo.currentData())
        self.reference_row.setVisible(name.startswith("reference_"))
        explicit = name == "reference_target_align"
        self.chain_row.setVisible(explicit or name in {"interface_detail", "mass_residue_colors"})
        self.reference_chain_combo.setVisible(explicit)
        self.chain_layout.labelForField(self.reference_chain_combo).setVisible(explicit)
        self.interface_row.setVisible(name == "interface_detail")
        self.view_layers.set_view("interface" if name == "interface_detail" else name)

    def configure_connection(self):
        self.connection_dialog = AIConnectionDialog(self)
        if self.connection_dialog.exec_() == QtWidgets.QDialog.Accepted:
            self.refresh_connection()

    def selected_steps(self):
        editors = command_editors(self.panel)
        return {self.triggers.item(i).data(QtCore.Qt.UserRole):
                editors[self.triggers.item(i).data(QtCore.Qt.UserRole)].toPlainText()
                for i in range(self.triggers.count())
                if self.triggers.item(i).checkState() == QtCore.Qt.Checked}

    def _has_draft(self):
        return bool(self.preview_editors) or bool(self.request_edit.toPlainText().strip())

    def _update_discard_button(self):
        self.discard_button.setEnabled(self._has_draft() and self.process is None)

    def discard_draft(self):
        if not confirm_destructive(
                self, "Discard draft?", "Clear the request and all command previews?",
                confirm_text="Discard draft"):
            return
        self._clear_previews()
        self.request_edit.clear()
        self.request_payload = {}
        self.request_steps = {}
        self.draft_context = None
        self.draft_steps = {}
        self.response = None
        self.insert_button.setEnabled(False)
        self.apply_view_button.setEnabled(False)
        self._update_discard_button()
        self.feedback("Draft discarded")

    def _clear_previews(self):
        while self.preview_layout.count():
            item = self.preview_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.preview_editors = {}
        self.preview_sections = {}

    def show_drafts(self, drafts, *, local_presets=False):
        self._clear_previews()
        self.draft_context = dict(self.context)
        self.draft_steps = dict(self.request_steps)
        self.draft_local_presets = local_presets
        for index, (key, text) in enumerate(drafts.items()):
            section = _draft_disclosure(self.preview_layout, key, text)
            section["toggle"].setChecked(index == 0)
            self.preview_sections[key] = section
            self.preview_editors[key] = section["editor"]
        self.preview_layout.addStretch()
        self.insert_button.setEnabled(True)
        self.apply_view_button.setEnabled(True)
        self._update_discard_button()

    def use_preset(self):
        from .ai_commands import SCHEMA
        try:
            self.context = current_context(self.panel)
            self.request_steps = self.selected_steps()
            if not self.request_steps:
                raise ValueError("Select a trigger first")
            name = str(self.preset_combo.currentData())
            if name.startswith("saved:"):
                saved = self.saved_presets[name[6:]]
                missing = set(self.request_steps) - set(saved)
                if missing:
                    raise ValueError("Saved preset has no commands for: " + ", ".join(sorted(missing)))
                drafts = self._parse_texts({key: saved[key] for key in self.request_steps},
                                          self.request_steps, self.context)
                self.show_drafts(drafts, local_presets=True)
                self.feedback("Saved preset ready")
                return
            reference = self.reference_combo.currentData()
            commands, note = viewing_preset(
                self.preset_combo.currentData(), self.context["object"], cmd,
                reference_name=reference,
                reference_object=self.context["review_objects"].get(reference, ""),
                interface_mode=self.interface_mode.currentData(),
                contact_radius=self.contact_radius.currentData(),
                sidechain_scope=self.sidechain_scope.currentData(),
                **self.view_layers.arguments(),
                **({key + "_chain": getattr(self, key + "_chain_combo").currentData()
                    for key in ("target", "binder", "reference")}
                   if self.chain_row.isVisible() else {}))
            document = {"schema": SCHEMA, "steps": [
                {"step_id": key, "commands": commands} for key in self.request_steps]}
            drafts = parse_draft(json.dumps(document), self.request_steps, self.context, cmd, local_presets=True)
            self.show_drafts(drafts, local_presets=True)
            self.feedback(note or "Preset ready")
        except Exception as exc:
            self.feedback(str(exc), True)

    def feedback(self, text, error=False):
        if error:
            record_error("AI command generation failed")
        from pymolplugins.ui.tokens import get_theme

        theme = get_theme()
        self.status.setText(text)
        self.status.setStyleSheet("color: " + (theme.status_error_fg if error else theme.status_info_fg) + ";")

    def _parse_texts(self, texts, steps, context):
        from .ai_commands import SCHEMA
        document = {"schema": SCHEMA, "steps": [
            {"step_id": key, "commands": [line for line in text.splitlines()
                                        if line.strip() and not line.lstrip().startswith("#")]}
            for key, text in texts.items()]}
        return parse_draft(json.dumps(document), steps, context, cmd, local_presets=True)

    def save_preset(self):
        try:
            texts = ({key: edit.toPlainText() for key, edit in self.preview_editors.items()}
                     if self.preview_editors else self.selected_steps())
            if not texts:
                raise ValueError("Select a trigger with commands first")
            drafts = self._parse_texts(texts, texts, current_context(self.panel))
            name, ok = QtWidgets.QInputDialog.getText(self, "Save command preset", "Preset name")
            if not ok or not name.strip():
                return
            name = name.strip()
            if name in self.saved_presets and not confirm_destructive(
                    self,
                    "Replace saved preset?",
                    f'Replace the saved preset "{name}"?',
                    confirm_text="Replace preset",
                    detail="Its previously saved commands will be overwritten.",
            ):
                return
            self.saved_presets[name] = drafts
            settings = window_settings()
            settings.setValue("command_presets", json.dumps(self.saved_presets, ensure_ascii=False))
            settings.sync()
            if settings.status() != QtCore.QSettings.NoError:
                raise OSError("Could not save command presets")
            key = "saved:" + name
            if self.preset_combo.findData(key) < 0:
                self.preset_combo.addItem("Saved · " + name, key)
            self.preset_combo.setCurrentIndex(self.preset_combo.findData(key))
            self.feedback("Preset saved: " + name)
        except Exception as exc:
            self.feedback(str(exc), True)

    def _generation_status(self):
        seconds = self.elapsed.elapsed() // 1000
        self.feedback(f"Generating · {self.connection_label.text()} · {seconds}s / {_GENERATION_TIMEOUT_S}s")

    def generate(self):
        if self.process is not None:
            return
        steps = self.selected_steps()
        request = self.request_edit.toPlainText().strip()
        if not steps or not request:
            self.feedback("Choose at least one trigger and describe the requested commands", True)
            return
        self.response = None
        self.insert_button.setEnabled(False)
        self.apply_view_button.setEnabled(False)
        try:
            self.context = current_context(self.panel)
            if not self.context["object"] or not cmd.count_atoms(self.context["object"]):
                raise ValueError("Open a candidate structure first so commands can be checked")
            self.request_steps = steps
            self.request_payload = {
                "instructions": build_prompt(self.request_steps, cmd.get_names("objects"), self.context),
                "input": request, "schema": output_schema(self.request_steps)}
            connection = connection_settings()
            program, arguments = custom_provider_process() if connection["mode"] == "custom" else provider_process()
            process = QtCore.QProcess(self)
            self.process = process
            # Credentials are sent only over stdin, never stored in request_payload/logs.
            payload = dict(self.request_payload, connection=connection if connection["mode"] == "custom" else {"mode": "codex"})
            process.started.connect(lambda: process.write((json.dumps(payload) + "\n").encode("utf-8"))
                                    if process is self.process else process.closeWriteChannel())
            process.finished.connect(lambda code, status: self.finished(process, code))
            process.errorOccurred.connect(lambda error: self.process_error(process, error))
            self.generate_button.setEnabled(False)
            self.discard_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.triggers.setEnabled(False)
            for widget in (self.preset_combo, self.preset_button, self.connection_button, self.request_edit):
                widget.setEnabled(False)
            self.progress.show()
            self.elapsed.start()
            self._generation_status()
            self.status_timer.start(1000)
            self.deadline.start(_GENERATION_TIMEOUT_S * 1000)
            process.start(program, arguments)
        except Exception as exc:
            self._idle()
            self.feedback(str(exc), True)

    def process_error(self, process, error):
        if process is self.process and error == QtCore.QProcess.FailedToStart:
            self.cancel("Cannot start the selected AI connection helper")

    def _idle(self):
        self.deadline.stop()
        self.status_timer.stop()
        self.progress.hide()
        self.generate_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.triggers.setEnabled(True)
        for widget in (self.preset_combo, self.preset_button, self.connection_button, self.request_edit):
            widget.setEnabled(True)
        self.insert_button.setEnabled(bool(self.preview_editors))
        self.apply_view_button.setEnabled(bool(self.preview_editors))
        self._update_discard_button()

    def finished(self, process, code):
        if process is not self.process:
            process.deleteLater()
            return
        self.process = None
        self._idle()
        try:
            if code != 0:
                raise ValueError("AI helper exited unsuccessfully; check the selected connection")
            response = _strict_json_loads(bytes(process.readAllStandardOutput()).decode("utf-8"))
            if response.get("ok") is not True:
                raise ValueError(response.get("error", "AI request failed"))
            self.receive_response(response)
        except Exception as exc:
            self.feedback("Failed — " + str(exc), True)
        process.deleteLater()

    def receive_response(self, response):
        """One commit boundary for received model text; invalid text changes no editor."""
        self.insert_button.setEnabled(False)
        try:
            drafts = parse_draft(response["text"], self.request_steps, self.context, cmd)
            self.response = response
            self.show_drafts(drafts)
            identity = " / ".join(str(response[key]) for key in ("provider", "model") if response.get(key))
            self.feedback("Draft ready" + (" · " + identity if identity else ""))
        except Exception as exc:
            self.insert_button.setEnabled(bool(self.preview_editors))
            self.feedback("Failed — " + str(exc), True)

    def cancel(self, message="Cancelled — existing editors unchanged"):
        process, self.process = self.process, None
        if process is not None:
            process.write(b"cancel\n")
            process.closeWriteChannel()
        self._idle()
        self.feedback(message)

    def insert(self, execute=False):
        from .ai_commands import SCHEMA
        try:
            editors = command_editors(self.panel)
            if current_context(self.panel) != self.draft_context or any(
                    key not in editors or editors[key].toPlainText() != text
                    for key, text in self.draft_steps.items()):
                raise ValueError("Structure or editors changed while generating; generate a fresh draft")
            document = {"schema": SCHEMA, "steps": [
                {"step_id": key, "commands": [line for line in edit.toPlainText().splitlines()
                                              if line.strip() and not line.lstrip().startswith("#")]}
                for key, edit in self.preview_editors.items()]}
            drafts = parse_draft(json.dumps(document), self.draft_steps, self.draft_context, cmd,
                                 local_presets=self.draft_local_presets)
        except Exception as exc:
            self.feedback("Not inserted — " + str(exc), True)
            return
        if not confirm_destructive(
                self,
                "Apply commands and view current candidate?" if execute else "Replace selected command drafts?",
                ("Apply these commands and reload the current candidate?"
                 if execute else
                 "Replace drafts for %d selected triggers?" % len(drafts)),
                confirm_text="Apply and reload" if execute else "Replace drafts",
                detail=("On-open Review steps will execute. After-label commands are saved for future labels."
                        if execute else
                        "Other editors are unchanged. Nothing will execute. Use Save commands in Saved review commands when ready."),
        ):
            return
        for key, text in drafts.items():
            editors[key].setPlainText(text)
        if execute and not self.panel._apply_commands_and_view(confirmed=True):
            self.feedback("Commands could not be applied; check the editor error.", True)
            return
        self.accept()

    def reject(self):
        if self.process is not None:
            self.cancel()
        super().reject()

    def can_resume(self):
        if self.result() == self.Accepted or not self._has_draft():
            return False
        if self.open_context != current_context(self.panel):
            return False
        trigger_keys = [self.triggers.item(i).data(QtCore.Qt.UserRole)
                        for i in range(self.triggers.count())]
        return trigger_keys == list(command_editors(self.panel))

    def open_mode(self, preset):
        self.preset_only = preset
        self.generation_toggle.setVisible(preset)
        self.generation_toggle.setChecked(False)
        self.generation_controls.setVisible(not preset)
        if preset:
            if self.preset_combo.currentIndex() == 0 and not self.preview_editors:
                self.preset_combo.setCurrentIndex(1)
            self.preset_combo.setFocus()
        else:
            self.request_edit.setFocus()
        self.exec_()


def show_ai_commands(panel, preset=False):
    dialog = getattr(panel, "ai_dialog", None)
    if dialog is None or not hasattr(dialog, "discard_button") or not dialog.can_resume():
        if dialog is not None:
            dialog.deleteLater()
        dialog = panel.ai_dialog = AICommandDialog(panel, preset=preset)
    dialog.open_mode(preset)
