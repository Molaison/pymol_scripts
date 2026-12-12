"""Native Qt pickers for reopening saved Studio inputs and results."""

import re

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.ui.panel_style import apply_style, thin_scrollbars
from pymolplugins.ui.tokens import SPACING

from .ui import CompactLabel, section_label

Signal = getattr(QtCore, "Signal", None) or QtCore.pyqtSignal

_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_NODE_KIND_NAMES = {
    "draft": "输入",
    "input": "保存的输入",
    "output": "生成结果",
}


class SessionHistoryDialog(QtWidgets.QDialog):
    """Unified Master-Detail picker for Studio workspaces, structures, and legacy sessions."""

    _workspaceLoaded = Signal(str, object)
    _workspaceFailed = Signal(str, str)

    def __init__(self, parent, catalog, error=None, workspace_loader=None):
        super().__init__(parent)
        self._workspace_loader = workspace_loader
        self._workspace_cache: dict[str, dict] = {}
        self._loading_workspaces: set[str] = set()
        self._active_workspace_id = None
        self._closed = False

        self.setWindowTitle("恢复会话")
        self.resize(700 if workspace_loader is not None else 560, 420)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(SPACING["sm"])

        if error:
            note = QtWidgets.QLabel("无法读取历史列表。仍可用 session ID 恢复。")
            note.setWordWrap(True)
            note.setToolTip(str(error))
            note.setProperty("role", "error")
            layout.addWidget(note)

        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)

        # Left pane: search + workspaces/legacy sessions + manual session ID
        left_pane = QtWidgets.QWidget(self.splitter)
        left_layout = QtWidgets.QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, SPACING["xs"], 0)
        left_layout.setSpacing(SPACING["xs"])
        left_layout.addWidget(section_label("工作区与会话"))

        self.search = QtWidgets.QLineEdit(placeholderText="搜索工作区、会话名称或 ID")
        self.search.setAccessibleName("搜索历史会话")
        left_layout.addWidget(self.search)

        self.list = QtWidgets.QListWidget()
        self.list.setAccessibleName("历史会话")
        thin_scrollbars(self.list)
        left_layout.addWidget(self.list, 1)

        self.manual = QtWidgets.QLineEdit(placeholderText="粘贴已知的 session ID")
        self.manual.setAccessibleName("直接输入 session ID")
        left_layout.addWidget(self.manual)

        # Right pane: inline workspace structure nodes + open-as-input toggle
        right_pane = QtWidgets.QWidget(self.splitter)
        right_layout = QtWidgets.QVBoxLayout(right_pane)
        right_layout.setContentsMargins(SPACING["xs"], 0, 0, 0)
        right_layout.setSpacing(SPACING["xs"])
        right_layout.addWidget(section_label("工作区结构"))

        self.detail_status = CompactLabel("请选择左侧工作区或会话")
        self.detail_status.setProperty("role", "muted")
        right_layout.addWidget(self.detail_status)

        self.node_list = QtWidgets.QListWidget()
        self.node_list.setAccessibleName("工作区结构节点")
        thin_scrollbars(self.node_list)
        right_layout.addWidget(self.node_list, 1)

        self.as_input = QtWidgets.QCheckBox("作为新输入打开")
        self.as_input.setToolTip("以所选结构为起点创建新的可编辑输入，不覆盖原历史节点")
        self.as_input.setEnabled(False)
        right_layout.addWidget(self.as_input)

        self.splitter.addWidget(left_pane)
        self.splitter.addWidget(right_pane)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([310, 350])
        if workspace_loader is None:
            right_pane.hide()
        layout.addWidget(self.splitter, 1)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Open | QtWidgets.QDialogButtonBox.Cancel
        )
        self.open_button = buttons.button(QtWidgets.QDialogButtonBox.Open)
        self.open_button.setText("恢复")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._workspaceLoaded.connect(self._on_workspace_loaded)
        self._workspaceFailed.connect(self._on_workspace_failed)
        self.list.itemSelectionChanged.connect(self._list_changed)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        self.node_list.itemSelectionChanged.connect(self._node_changed)
        self.node_list.itemDoubleClicked.connect(lambda _: self.accept())
        self.search.textChanged.connect(self._filter)
        self.manual.textChanged.connect(self._refresh_button)

        self._populate(catalog or {})
        self._refresh_button()
        apply_style(self, "rfd4SessionHistory")

    def _populate(self, catalog):
        entries = [
            (row, "workspace", "id", "工作区") for row in catalog.get("workspaces", [])
        ] + [
            (row, "session", "session_id", "旧会话") for row in catalog.get("legacy_sessions", [])
        ]
        entries.sort(key=lambda entry: entry[0].get("updated_at") or 0, reverse=True)
        for row, kind, id_key, title in entries:
            identity = row.get(id_key, "")
            if not isinstance(identity, str) or _SESSION_ID.fullmatch(identity) is None:
                continue
            label = row.get("name") or identity
            item = QtWidgets.QListWidgetItem(f"{label} · {title}")
            item.setData(QtCore.Qt.UserRole, (kind, identity, label))
            item.setToolTip(identity)
            self.list.addItem(item)
            if kind == "workspace" and isinstance(row.get("nodes"), list):
                self._workspace_cache[identity] = row
        if self.list.count():
            self.list.setCurrentRow(0)

    def _filter(self, text):
        query = text.strip().casefold()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(query not in f"{item.text()} {item.toolTip()}".casefold())
        current = self.list.currentItem()
        if current is None or current.isHidden():
            self._clear_detail("没有匹配的可见项")
        self._refresh_button()

    def _clear_detail(self, message: str):
        self._active_workspace_id = None
        self.node_list.clear()
        self.node_list.setEnabled(False)
        self.as_input.setChecked(False)
        self.as_input.setEnabled(False)
        self.detail_status.setText(message)

    def _list_changed(self):
        item = self.list.currentItem()
        if item is not None:
            self.manual.clear()
        if item is None or item.isHidden():
            self._clear_detail("请选择左侧工作区或会话")
            self._refresh_button()
            return
        kind, identity, label = item.data(QtCore.Qt.UserRole)
        if kind == "session":
            self._clear_detail(f"旧会话「{label}」· 将直接恢复")
            self._refresh_button()
            return
        if self._workspace_loader is None:
            self._clear_detail(f"工作区「{label}」· 点击恢复以选择结构")
            self._refresh_button()
            return
        self._load_workspace_nodes(identity, label)
        self._refresh_button()

    def _load_workspace_nodes(self, workspace_id: str, label: str):
        self._active_workspace_id = workspace_id
        if workspace_id in self._workspace_cache:
            self._render_workspace_nodes(workspace_id, self._workspace_cache[workspace_id])
            return
        self.node_list.clear()
        self.node_list.setEnabled(False)
        self.as_input.setChecked(False)
        self.as_input.setEnabled(False)
        self.detail_status.setText(f"正在读取「{label}」中的结构…")
        if workspace_id in self._loading_workspaces:
            return
        self._loading_workspaces.add(workspace_id)

        def on_loaded(workspace):
            if self._closed:
                return
            try:
                self._workspaceLoaded.emit(workspace_id, workspace)
            except RuntimeError:
                pass

        def on_error(err):
            if self._closed:
                return
            try:
                self._workspaceFailed.emit(workspace_id, str(err))
            except RuntimeError:
                pass

        try:
            self._workspace_loader(workspace_id, on_loaded, on_error)
        except Exception as err:
            on_error(err)

    def _on_workspace_loaded(self, workspace_id: str, workspace):
        self._loading_workspaces.discard(workspace_id)
        if self._closed:
            return
        data = workspace if isinstance(workspace, dict) else {}
        self._workspace_cache[workspace_id] = data
        if workspace_id == self._active_workspace_id:
            self._render_workspace_nodes(workspace_id, data)
            self._refresh_button()

    def _on_workspace_failed(self, workspace_id: str, error_text: str):
        self._loading_workspaces.discard(workspace_id)
        if self._closed or workspace_id != self._active_workspace_id:
            return
        self.node_list.clear()
        self.node_list.setEnabled(False)
        self.as_input.setChecked(False)
        self.as_input.setEnabled(False)
        self.detail_status.setText(f"读取结构失败：{error_text}")
        self.detail_status.set_error(True)
        self._refresh_button()

    def _render_workspace_nodes(self, workspace_id: str, workspace: dict):
        nodes = workspace.get("nodes") or []
        self.node_list.blockSignals(True)
        self.node_list.clear()
        selected_row = 0
        selected_id = workspace.get("selected_node_id")
        for idx, node in enumerate(nodes):
            name = node.get("name") or node.get("id", "")
            kind_badge = _NODE_KIND_NAMES.get(node.get("kind"), "保存的结构")
            item = QtWidgets.QListWidgetItem(f"[{kind_badge}]  {name}")
            item.setData(QtCore.Qt.UserRole, node)
            item.setToolTip(f"{name} · {kind_badge}\nID: {node.get('id', '')}")
            self.node_list.addItem(item)
            if selected_id and node.get("id") == selected_id:
                selected_row = idx
        self.node_list.blockSignals(False)

        if nodes:
            self.node_list.setEnabled(True)
            self.node_list.setCurrentRow(selected_row)
            ws_name = workspace.get("name") or workspace_id
            self.detail_status.setText(f"{ws_name} · 共 {len(nodes)} 个结构")
            self._node_changed()
        else:
            self.node_list.setEnabled(False)
            self.as_input.setChecked(False)
            self.as_input.setEnabled(False)
            self.detail_status.setText("此工作区没有可恢复的结构。")

    def _node_changed(self):
        item = self.node_list.currentItem()
        node = item.data(QtCore.Qt.UserRole) if item is not None else None
        allow_as_input = isinstance(node, dict) and node.get("kind") in ("input", "output")
        self.as_input.setEnabled(allow_as_input)
        if not allow_as_input:
            self.as_input.setChecked(False)
        self._refresh_button()

    def selected(self):
        identity = self.manual.text().strip()
        if identity:
            return ("session", identity, "") if _SESSION_ID.fullmatch(identity) else None
        item = self.list.currentItem()
        if item is None or item.isHidden():
            return None
        kind, identity, label = item.data(QtCore.Qt.UserRole)
        if kind == "session":
            return ("session", identity, label)
        if self._workspace_loader is None:
            return ("workspace", identity, label)
        node_item = self.node_list.currentItem()
        if node_item is None:
            return None
        node = node_item.data(QtCore.Qt.UserRole)
        if not isinstance(node, dict):
            return None
        return ("workspace_node", identity, node, self.as_input.isChecked())

    def _refresh_button(self, *_):
        self.open_button.setEnabled(self.selected() is not None)

    def accept(self):
        if self.selected() is not None:
            super().accept()

    def done(self, result):
        self._closed = True
        super().done(result)

    def closeEvent(self, event):
        self._closed = True
        super().closeEvent(event)


class WorkspaceStructureDialog(QtWidgets.QDialog):
    def __init__(self, parent, workspace):
        super().__init__(parent)
        self.setWindowTitle(workspace.get("name") or "选择历史结构")
        self.resize(430, 0)
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.nodes = QtWidgets.QComboBox()
        self.nodes.setAccessibleName("历史结构")
        kind_names = dict(_NODE_KIND_NAMES)
        for node in workspace["nodes"]:
            name = node.get("name") or node["id"]
            kind = kind_names.get(node.get("kind"), "保存的结构")
            self.nodes.addItem(f"{name} · {kind}", node)
            if node["id"] == workspace.get("selected_node_id"):
                self.nodes.setCurrentIndex(self.nodes.count() - 1)
        form.addRow("结构", self.nodes)
        layout.addLayout(form)
        self.as_input = QtWidgets.QCheckBox("作为新输入打开")
        layout.addWidget(self.as_input)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Open | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.button(QtWidgets.QDialogButtonBox.Open).setText("恢复")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.nodes.currentIndexChanged.connect(self._update_options)
        self._update_options()
        apply_style(self, "rfd4WorkspaceHistory")

    def _update_options(self, *_):
        result = self.nodes.currentData().get("kind") in ("input", "output")
        self.as_input.setEnabled(result)
        if not result:
            self.as_input.setChecked(False)
