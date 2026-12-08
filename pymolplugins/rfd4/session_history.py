"""Native Qt pickers for reopening saved Studio inputs and results."""

import re

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.annotation.panel_style import apply_style


_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class SessionHistoryDialog(QtWidgets.QDialog):
    def __init__(self, parent, catalog, error=None):
        super().__init__(parent)
        self.setWindowTitle("恢复会话")
        self.resize(510, 370)
        layout = QtWidgets.QVBoxLayout(self)
        if error:
            note = QtWidgets.QLabel("无法读取历史列表。仍可用 session ID 恢复。")
            note.setWordWrap(True)
            note.setToolTip(error)
            layout.addWidget(note)
        self.search = QtWidgets.QLineEdit(placeholderText="搜索工作区、会话名称或 ID")
        self.search.setAccessibleName("搜索历史会话")
        layout.addWidget(self.search)
        self.list = QtWidgets.QListWidget()
        self.list.setAccessibleName("历史会话")
        layout.addWidget(self.list)
        self.manual = QtWidgets.QLineEdit(placeholderText="粘贴已知的 session ID")
        self.manual.setAccessibleName("直接输入 session ID")
        layout.addWidget(self.manual)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Open | QtWidgets.QDialogButtonBox.Cancel)
        self.open_button = buttons.button(QtWidgets.QDialogButtonBox.Open)
        self.open_button.setText("恢复")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._populate(catalog)
        self.list.itemSelectionChanged.connect(self._list_changed)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        self.search.textChanged.connect(self._filter)
        self.manual.textChanged.connect(self._refresh_button)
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
        if self.list.count():
            self.list.setCurrentRow(0)

    def _filter(self, text):
        query = text.strip().casefold()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(query not in f"{item.text()} {item.toolTip()}".casefold())
        self._refresh_button()

    def _list_changed(self):
        if self.list.currentItem() is not None:
            self.manual.clear()
        self._refresh_button()

    def selected(self):
        identity = self.manual.text().strip()
        if identity:
            return ("session", identity, "") if _SESSION_ID.fullmatch(identity) else None
        item = self.list.currentItem()
        return item.data(QtCore.Qt.UserRole) if item is not None and not item.isHidden() else None

    def _refresh_button(self, *_):
        self.open_button.setEnabled(self.selected() is not None)

    def accept(self):
        if self.selected() is not None:
            super().accept()


class WorkspaceStructureDialog(QtWidgets.QDialog):
    def __init__(self, parent, workspace):
        super().__init__(parent)
        self.setWindowTitle(workspace.get("name") or "选择历史结构")
        self.resize(430, 0)
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.nodes = QtWidgets.QComboBox()
        self.nodes.setAccessibleName("历史结构")
        kind_names = {"draft": "输入", "input": "保存的输入", "output": "生成结果"}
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
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Open | QtWidgets.QDialogButtonBox.Cancel)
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
