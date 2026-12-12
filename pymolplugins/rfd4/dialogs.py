"""Native Qt dialogs for multi-endpoint pooling, revision history, and presets."""

from __future__ import annotations

from datetime import datetime
import inspect
import os
from typing import Callable, Optional, Union

from pymol.Qt import QtCore, QtWidgets

from pymolplugins.ui.interactions import confirm_destructive, install_wheel_guard, set_inline_validity
from pymolplugins.ui.panel_style import ErrorBanner, apply_style, thin_scrollbars
from pymolplugins.ui.tokens import SPACING

from .client import ApiClient, EndpointPool
from .store import ConditionPresetStore, RevisionTimeline
from .ui import CompactLabel, button, primary, section_label


def _fmt_time(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def _invoke_save_preset(
    callback: Union[Callable[[str, str, str], dict], Callable[[str, str], dict]],
    session_id: str,
    name: str,
    description: str,
) -> dict:
    """Invoke preset save callback with (sid, name, desc), falling back to legacy (name, desc)."""
    try:
        params = list(inspect.signature(callback).parameters.values())
    except (TypeError, ValueError):
        return callback(session_id, name, description)  # type: ignore[misc]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if has_varargs or len(positional) >= 3:
        return callback(session_id, name, description)  # type: ignore[misc]
    return callback(name, description)  # type: ignore[misc]


class ConnectionPoolDialog(QtWidgets.QDialog):
    """Configure primary Studio endpoint plus optional secondary GPU server pool."""

    def __init__(
        self,
        parent,
        *,
        primary_url: str,
        primary_token: str,
        remember: bool,
        pool: EndpointPool,
        env_token_url: Optional[str] = None,
        token_loader: Optional[Callable[[str], str]] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("连接与算力节点池")
        self.resize(560, 460)
        self._pool = pool
        self._initial_primary_url = str(primary_url or "").strip().rstrip("/")
        self._env_token_url = str(env_token_url or "").strip().rstrip("/")
        self._token_loader = token_loader or (lambda _url: "")
        self._url_edited = False
        self._token_edited = False

        root = QtWidgets.QVBoxLayout(self)
        root.setSpacing(SPACING["sm"])

        root.addWidget(section_label("主 RFD4 Studio 服务"))
        form = QtWidgets.QFormLayout()
        self.url_edit = QtWidgets.QLineEdit(primary_url)
        self.url_edit.setPlaceholderText("HTTPS 服务根地址，或 SSH 转发 http://127.0.0.1:端口")
        self.url_edit.setToolTip("HTTPS 服务根地址；SSH 转发可使用 http://127.0.0.1:端口")
        self.token_edit = QtWidgets.QLineEdit(primary_token)
        self.token_edit.setEchoMode(QtWidgets.QLineEdit.Password)
        self.url_edit.textEdited.connect(self._on_primary_url_edited)
        self.token_edit.textEdited.connect(self._on_primary_token_edited)
        self.remember_check = QtWidgets.QCheckBox("启动时自动连接")
        self.remember_check.setChecked(remember)
        self.remember_check.setToolTip(
            "下次打开插件自动尝试连接此地址（访问令牌仅保存在当前会话内存中，绝不写入磁盘）。"
        )
        form.addRow("服务根地址", self.url_edit)
        form.addRow("访问令牌", self.token_edit)
        form.addRow(self.remember_check)
        root.addLayout(form)

        root.addWidget(section_label("附加算力节点（多服务器 / 多端口并行分片）"))
        hint = CompactLabel("可选：添加其他已运行 RFD4 Studio 的节点，生成时自动跨节点多卡分片并发。")
        hint.setProperty("role", "muted")
        root.addWidget(hint)

        self.nodes_table = QtWidgets.QTableWidget(0, 4)
        self.nodes_table.setHorizontalHeaderLabels(["启用", "名称", "服务地址", "状态 / 后端"])
        self.nodes_table.verticalHeader().hide()
        self.nodes_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.nodes_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.nodes_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.nodes_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.nodes_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.nodes_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        thin_scrollbars(self.nodes_table)
        root.addWidget(self.nodes_table, 1)

        add_row1 = QtWidgets.QHBoxLayout()
        add_row1.setSpacing(SPACING["xs"])
        self.extra_label = QtWidgets.QLineEdit()
        self.extra_label.setPlaceholderText("节点名称（如 GPU-B）")
        self.extra_label.setMaximumWidth(150)
        self.extra_url = QtWidgets.QLineEdit()
        self.extra_url.setPlaceholderText("服务地址：https://... 或 http://127.0.0.1:17863")
        add_row1.addWidget(self.extra_label)
        add_row1.addWidget(self.extra_url, 1)
        root.addLayout(add_row1)

        add_row2 = QtWidgets.QHBoxLayout()
        add_row2.setSpacing(SPACING["xs"])
        self.extra_token = QtWidgets.QLineEdit()
        self.extra_token.setPlaceholderText("访问令牌（留空复用内存令牌）")
        self.extra_token.setEchoMode(QtWidgets.QLineEdit.Password)
        add_row2.addWidget(self.extra_token, 1)
        button("添加节点", self._add_node, add_row2)
        rm_btn = button("移除所选", self._remove_selected, add_row2)
        rm_btn.setProperty("role", "danger")
        root.addLayout(add_row2)

        self.error_banner = ErrorBanner(self)
        root.addWidget(self.error_banner)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        ok_btn = buttons.button(QtWidgets.QDialogButtonBox.Ok)
        ok_btn.setText("连接并应用")
        primary(ok_btn)
        buttons.accepted.connect(self._accept_validated)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._extra_nodes: list[dict] = []
        self._load_existing_pool(primary_url)
        apply_style(self, "rfd4ConnectionPool")
        install_wheel_guard(self)

    def _on_primary_url_edited(self):
        self._url_edited = True
        self._token_edited = False
        self.token_edit.clear()
        set_inline_validity(self.url_edit, True)

    def _on_primary_token_edited(self):
        self._token_edited = True

    def _load_existing_pool(self, primary_url: str):
        norm_primary = primary_url.strip().rstrip("/")
        for state in self._pool.states():
            if state.config.url == norm_primary:
                continue
            status = (
                f"{len(state.backend_ids)} 后端 ({', '.join(state.backend_ids[:3])})"
                if state.connected
                else (state.error or "未连接")
            )
            self._extra_nodes.append(
                {
                    "url": state.config.url,
                    "label": state.config.label or state.config.url,
                    "token": state.config.token,
                    "enabled": state.config.enabled,
                    "status": status,
                }
            )
        self._refresh_table()

    def _refresh_table(self):
        self.nodes_table.setRowCount(len(self._extra_nodes))
        for row, entry in enumerate(self._extra_nodes):
            check_item = QtWidgets.QTableWidgetItem("")
            check_item.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
            check_item.setCheckState(QtCore.Qt.Checked if entry["enabled"] else QtCore.Qt.Unchecked)
            self.nodes_table.setItem(row, 0, check_item)
            self.nodes_table.setItem(row, 1, QtWidgets.QTableWidgetItem(entry["label"]))
            self.nodes_table.setItem(row, 2, QtWidgets.QTableWidgetItem(entry["url"]))
            self.nodes_table.setItem(row, 3, QtWidgets.QTableWidgetItem(entry.get("status", "待连接")))

    def _sync_enabled_from_table(self):
        for row, entry in enumerate(self._extra_nodes):
            item = self.nodes_table.item(row, 0)
            if item is not None:
                entry["enabled"] = item.checkState() == QtCore.Qt.Checked

    def _add_node(self):
        self._sync_enabled_from_table()
        raw_url = self.extra_url.text().strip().rstrip("/")
        if not raw_url:
            set_inline_validity(self.extra_url, False, "请输入有效的节点 URL")
            return
        try:
            ApiClient(raw_url, "")
        except ValueError as err:
            set_inline_validity(self.extra_url, False, str(err))
            self.error_banner.show_message(str(err))
            return
        set_inline_validity(self.extra_url, True)
        self.error_banner.clear()
        token = self.extra_token.text().strip()
        if not token:
            try:
                token = str(self._token_loader(raw_url) or "")
            except Exception:
                token = ""
        label = self.extra_label.text().strip() or raw_url.split("://", 1)[-1]
        for entry in self._extra_nodes:
            if entry["url"] == raw_url:
                entry["label"] = label
                if token:
                    entry["token"] = token
                entry["enabled"] = True
                break
        else:
            self._extra_nodes.append(
                {"url": raw_url, "label": label, "token": token, "enabled": True, "status": "待连接"}
            )
        self.extra_url.clear()
        self.extra_label.clear()
        self.extra_token.clear()
        self._refresh_table()

    def _remove_selected(self):
        self._sync_enabled_from_table()
        rows = sorted({idx.row() for idx in self.nodes_table.selectedIndexes()}, reverse=True)
        for row in rows:
            if 0 <= row < len(self._extra_nodes):
                self._extra_nodes.pop(row)
        self._refresh_table()

    def _accept_validated(self):
        self._sync_enabled_from_table()
        raw_primary = self.url_edit.text().strip().rstrip("/")
        try:
            ApiClient(raw_primary, "")
        except ValueError as err:
            set_inline_validity(self.url_edit, False, str(err))
            self.error_banner.show_message(str(err))
            return
        set_inline_validity(self.url_edit, True)
        self.error_banner.clear()
        self.accept()

    def result_config(self) -> dict:
        self._sync_enabled_from_table()
        primary_url = self.url_edit.text().strip().rstrip("/")
        token = self.token_edit.text().strip()
        source = "manual" if (token and self._token_edited) else ("memory" if token else "none")
        if not token:
            try:
                token = str(self._token_loader(primary_url) or "")
            except Exception:
                token = ""
            if token:
                source = "memory"
            elif (
                not self._url_edited
                and self._env_token_url
                and primary_url == self._env_token_url
                and primary_url == self._initial_primary_url
            ):
                env_tok = os.environ.get("RFD4_ACCESS_TOKEN") or ""
                if env_tok:
                    token = env_tok
                    source = "env"
        extras = [e for e in self._extra_nodes if e["url"] != primary_url]
        return {
            "primary_url": primary_url,
            "primary_token": token,
            "primary_token_source": source,
            "remember": self.remember_check.isChecked(),
            "extra_nodes": extras,
        }


class RevisionHistoryDialog(QtWidgets.QDialog):
    """Non-modal viewer for session revision history, diffs, and parameter presets."""

    def __init__(
        self,
        parent,
        *,
        session_id: str,
        session_label: str,
        timeline: RevisionTimeline,
        preset_store: ConditionPresetStore,
        on_save_preset: Union[Callable[[str, str, str], dict], Callable[[str, str], dict]],
        on_apply_preset: Callable[[dict], None],
    ):
        super().__init__(parent)
        self.setModal(False)
        self._sid = session_id
        self._session_label = str(session_label or session_id)
        self.setWindowTitle(f"修订版本与预设 · {self._session_label}")
        self.resize(620, 440)
        self._timeline = timeline
        self._preset_store = preset_store
        self._on_save_preset = on_save_preset
        self._on_apply_preset = on_apply_preset

        root = QtWidgets.QVBoxLayout(self)
        root.setSpacing(SPACING["sm"])

        tabs = QtWidgets.QTabWidget()
        root.addWidget(tabs, 1)

        # Tab 1: Revision Timeline + Diff
        rev_page = QtWidgets.QWidget()
        rev_layout = QtWidgets.QVBoxLayout(rev_page)
        self.rev_list = QtWidgets.QListWidget()
        thin_scrollbars(self.rev_list)
        rev_layout.addWidget(self.rev_list, 1)
        rev_layout.addWidget(section_label("相对上一修订的条件变化"))
        self.diff_view = QtWidgets.QPlainTextEdit()
        self.diff_view.setReadOnly(True)
        self.diff_view.setMaximumHeight(130)
        rev_layout.addWidget(self.diff_view)
        self.rev_list.currentRowChanged.connect(self._show_diff)
        tabs.addTab(rev_page, "修订历史")

        # Tab 2: Parameter & Condition Presets
        preset_page = QtWidgets.QWidget()
        preset_layout = QtWidgets.QVBoxLayout(preset_page)
        save_row = QtWidgets.QHBoxLayout()
        self.preset_name = QtWidgets.QLineEdit()
        self.preset_name.setPlaceholderText("输入新预设名称（保存当前采样参数与条件摘要）")
        save_row.addWidget(self.preset_name, 1)
        primary(button("保存当前为预设", self._save_preset, save_row))
        preset_layout.addLayout(save_row)

        self.preset_list = QtWidgets.QListWidget()
        self.preset_list.itemDoubleClicked.connect(lambda _item: self._apply_selected_preset())
        thin_scrollbars(self.preset_list)
        preset_layout.addWidget(self.preset_list, 1)

        self.apply_rules_check = QtWidgets.QCheckBox("同时应用预设中的条件规则（按原原子索引）")
        self.apply_rules_check.setChecked(False)
        preset_layout.addWidget(self.apply_rules_check)

        action_row = QtWidgets.QHBoxLayout()
        action_row.setSpacing(SPACING["xs"])
        primary(button("应用所选预设", self._apply_selected_preset, action_row))
        del_btn = button("删除预设", self._delete_selected_preset, action_row)
        del_btn.setProperty("role", "danger")
        action_row.addStretch(1)
        preset_layout.addLayout(action_row)
        tabs.addTab(preset_page, "参数与条件预设")

        self.error_banner = ErrorBanner(self)
        root.addWidget(self.error_banner)

        footer = QtWidgets.QHBoxLayout()
        self.status = CompactLabel("")
        self.status.setProperty("role", "muted")
        footer.addWidget(self.status, 1)
        button("关闭", self.close, footer)
        root.addLayout(footer)

        self._entries = []
        self.refresh()
        apply_style(self, "rfd4RevisionHistory")
        install_wheel_guard(self)

    def refresh(self, session_id: Optional[str] = None, session_label: Optional[str] = None):
        if session_id is not None:
            self._sid = session_id
            if session_label is None:
                meta = self._timeline.session_meta(self._sid)
                resolved_label = str(meta.get("label") or self._sid)
            else:
                resolved_label = str(session_label)
            self._session_label = resolved_label
            self.setWindowTitle(f"修订版本与预设 · {self._session_label}")
        elif session_label is not None:
            self._session_label = str(session_label)
            self.setWindowTitle(f"修订版本与预设 · {self._session_label}")
        self._entries = list(reversed(self._timeline.history(self._sid)))
        self.rev_list.clear()
        for entry in self._entries:
            ts = _fmt_time(entry.timestamp)
            text = f"r{entry.revision} · {entry.summary}  ({ts})" if ts else f"r{entry.revision} · {entry.summary}"
            item = QtWidgets.QListWidgetItem(text)
            item.setData(QtCore.Qt.UserRole, entry)
            self.rev_list.addItem(item)
        if self._entries:
            self.rev_list.setCurrentRow(0)
        else:
            self.diff_view.setPlainText("暂无修订记录。")
        self._refresh_presets()

    def _show_diff(self, row: int):
        if row < 0 or row >= len(self._entries):
            self.diff_view.clear()
            return
        entry = self._entries[row]
        lines = list(entry.delta_lines or [])
        if not lines and row + 1 < len(self._entries):
            prev = self._entries[row + 1]
            lines = self._timeline.diff(self._sid, prev.revision, entry.revision)
        if not lines:
            lines = [entry.summary or "初始快照"]
        header = f"修订 r{entry.revision} · {entry.atom_count} 原子 · 链: {', '.join(entry.chain_ids) or '-'}"
        self.diff_view.setPlainText(header + "\n" + "\n".join(f"• {line}" for line in lines))

    def _refresh_presets(self):
        self.preset_list.clear()
        for preset in self._preset_store.list_presets():
            opts = preset.get("generation_options") or {}
            rules = preset.get("condition_rules") or []
            desc = (
                f"{preset.get('name', '')}  ·  thinking={opts.get('thinking', '-')}, "
                f"samples={opts.get('samples', '-')}, 条件规则 {len(rules)} 项"
            )
            item = QtWidgets.QListWidgetItem(desc)
            item.setData(QtCore.Qt.UserRole, preset)
            self.preset_list.addItem(item)

    def _save_preset(self):
        name = self.preset_name.text().strip()
        if not name:
            set_inline_validity(self.preset_name, False, "请输入预设名称")
            return
        set_inline_validity(self.preset_name, True)
        try:
            self.error_banner.clear()
            _invoke_save_preset(self._on_save_preset, self._sid, name, "")
            self.preset_name.clear()
            self._refresh_presets()
            self.status.setText(f"已保存预设「{name}」。")
        except Exception as err:
            self.error_banner.show_message(str(err))

    def _apply_selected_preset(self):
        item = self.preset_list.currentItem()
        if item is None:
            return
        preset = dict(item.data(QtCore.Qt.UserRole) or {})
        preset["_apply_condition_rules"] = bool(self.apply_rules_check.isChecked())
        try:
            self.error_banner.clear()
            self._on_apply_preset(preset)
            suffix = "（含条件规则）" if preset["_apply_condition_rules"] else "（采样参数）"
            self.status.setText(f"已应用预设「{preset.get('name', '')}」{suffix}。")
        except Exception as err:
            self.error_banner.show_message(str(err))

    def _delete_selected_preset(self):
        item = self.preset_list.currentItem()
        if item is None:
            return
        preset = item.data(QtCore.Qt.UserRole)
        name = preset.get("name", "")
        if not confirm_destructive(
            self,
            "删除预设",
            f"确定要永久删除预设「{name}」吗？此操作无法撤销。",
            confirm_text="删除",
            cancel_text="取消",
        ):
            return
        if self._preset_store.delete_preset(name):
            self._refresh_presets()
            self.status.setText(f"已删除预设「{name}」。")
