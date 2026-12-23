"""UI-only selection, draft, and score-cache coordination for the annotator."""

from concurrent.futures import ThreadPoolExecutor
import copy
from dataclasses import dataclass
from functools import partial
import traceback
from typing import Callable, Optional

from pymol.Qt import QtCore, QtGui, QtWidgets

from .review_config import clearing_choices, decode_value, encode_value, missing_required, validate_fields
from .review_widgets import AnnotationForm, AnnotationFieldsDialog, ScoreGuidanceDialog
from .score_summary import prepare_score_summary


_score_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="candidate-scores")


@dataclass(frozen=True)
class ReviewAction:
    message: str
    title: str = ""
    run: Optional[Callable] = None
    token: tuple = ()


def _shortcut_label(panel, binding):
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


class SelectionState:
    def __init__(self, panel, changed):
        self.panel, self.changed = panel, changed
        self.revision = 0
        self.updating = False
        self.current_id = ""
        panel.dataset_table.selectionModel().selectionChanged.connect(self._changed)

    @property
    def ids(self):
        if self.panel._table_mode != "active":
            return ()
        model = self.panel._dataset_model
        rows = self.panel.dataset_table.selectionModel().selectedRows()
        selected = (model.entry_id_at(row) for row in sorted(index.row() for index in rows))
        return tuple(entry_id for entry_id in selected if entry_id in self.panel._entry_id_to_active_index)

    def _changed(self, *_):
        if not self.updating:
            self.revision += 1
            self.changed()

    def clear(self):
        self.panel.dataset_table.clearSelection()

    def restore(self, entry_ids, cursor_id):
        model = self.panel._dataset_model
        selection_model = self.panel.dataset_table.selectionModel()
        flags = QtCore.QItemSelectionModel
        rows = sorted(row for entry_id in entry_ids
                      if entry_id in self.panel._entry_id_to_active_index
                      for row in (model.row_for_entry(entry_id),) if row >= 0)
        if not rows:
            self.updating = True
            try:
                selection_model.clearSelection()
                selection_model.setCurrentIndex(QtCore.QModelIndex(), flags.NoUpdate)
                self.revision += 1
            finally:
                self.updating = False
            return
        cursor_row = model.row_for_entry(cursor_id)
        if cursor_row < 0:
            cursor_row = rows[0]
        selection = QtCore.QItemSelection()
        start = end = rows[0]
        for row in rows[1:] + [None]:
            if row is not None and row == end + 1:
                end = row
                continue
            selection.select(model.index(start, 0), model.index(end, model.columnCount() - 1))
            start = end = row
        current = model.index(cursor_row, 2)
        self.updating = True
        try:
            selection_model.setCurrentIndex(current, flags.NoUpdate)
            selection_model.select(selection, flags.ClearAndSelect | flags.Rows)
            self.revision += 1
        finally:
            self.updating = False

    def select_entry(self, entry_id):
        if entry_id in self.panel._entry_id_to_active_index and self.ids != (entry_id,):
            self.restore((entry_id,), entry_id)

    def follow_current(self, entry_id):
        previous, self.current_id = self.current_id, entry_id
        if previous and entry_id != previous and self.ids == (previous,):
            self.select_entry(entry_id)


class ScoreController:
    def __init__(self, panel, owner):
        self.panel, self.owner = panel, owner
        self.signature = None
        self.rules_revision = 0
        self.future = None
        self.summary = None
        self.timer = QtCore.QTimer(panel)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self._ready)

    def refresh(self, selected_count=1):
        if getattr(self.panel, "score_dialog", None) is not None:
            self.panel.review.rebuild_form()
            return
        state = self.owner.STATE
        has_scores = (state.source_mode == "csv" and state.dataset is not None
                      and bool(state.display_columns)
                      and self.panel._table_mode != "preview")
        button = self.panel.review.form.score_button
        button.setVisible(has_scores)
        self.panel.score_footer.setVisible(has_scores and button.isChecked())
        if not has_scores:
            return
        signature = (state.dataset_generation, tuple(state.display_columns), self.rules_revision)
        if signature != self.signature:
            self.signature = signature
            self.summary = None
            if self.future is not None:
                self.future.cancel()
            if state.entries and state.display_columns:
                # Relative ranks keep the full filtered population, never just the review sample.
                population = self.owner._view_entries(state.all_entries) if state.sampling.get("enabled") else state.entries
                self.future = _score_pool.submit(prepare_score_summary, tuple(population), tuple(state.display_columns),
                                                copy.deepcopy(state.score_guidance), excluded=(state.path_column, state.id_column))
                self.timer.start()
            else:
                self.future = None
                self.timer.stop()
        entry = state.current_entry()
        cards = self.summary.cards(entry) if self.summary is not None and entry is not None else []
        self.panel.score_footer.show_scores(entry.display_name if entry else "No candidate", cards,
                                           state.filtered_count, selected_count, self.future is not None)

    def retain_on_reorder(self, previous_generation, generation):
        if self.signature is not None and self.signature[0] == previous_generation:
            self.signature = (generation, *self.signature[1:])

    def _ready(self):
        if self.future is None or not self.future.done():
            return
        future, self.future = self.future, None
        self.timer.stop()
        try:
            self.summary = future.result()
        except Exception as exc:
            traceback.print_exc()
            self.panel._show_error(f"Could not prepare score guidance: {exc}")
        self.refresh(max(1, len(self.panel.review.selection.ids)))

    def configure(self):
        dialog = ScoreGuidanceDialog(self.owner.STATE.display_columns, self.owner.STATE.score_guidance, self.panel)
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        self.apply_config(dialog.result_config)

    def apply_config(self, config):
        self.owner.STATE.score_guidance = config
        self.rules_revision += 1
        self.owner._save_current_dataset_state(background=True)
        self.refresh(max(1, len(self.panel.review.selection.ids)))

    def close(self):
        self.timer.stop()
        if self.future is not None:
            self.future.cancel()


class ReviewController:
    def __init__(self, panel, owner):
        self.panel, self.owner = panel, owner
        self.form = None
        self.form_signature = None
        self.form_targets = ()
        self.draft_store = None
        self.drafts = {}
        self.pending = None
        self.selection = SelectionState(panel, self.refresh)
        self.scores = ScoreController(panel, owner)

    def rebuild_form(self):
        self._migrate_score_dialog()
        scores_expanded = True
        if self.form is not None:
            if self.form.score_button.isCheckable():
                scores_expanded = self.form.score_button.isChecked()
            if self.form_targets and self.form.dirty:
                self.drafts[frozenset(self.form_targets)] = self.form.updates()
            self.panel.quick_values_layout.removeWidget(self.form)
            self.form.hide()
            self.form.deleteLater()
        footer = self.panel.score_footer
        self.form = AnnotationForm(self.owner._annotation_fields(), self.panel)
        self.form.score_button.setChecked(scores_expanded)
        self.form.score_button.toggled.connect(footer.setVisible)
        self.form.fieldChosen.connect(self._field_clicked)
        self.form.saveRequested.connect(self.save)
        self.form.advanceRequested.connect(self._advance_clicked)
        self.form.options_button.setMenu(self.panel.annotation_options_menu)
        self.install_labeled_review_action()
        self.form.changed.connect(self._draft_changed)
        self.panel.quick_values_layout.addWidget(self.form)
        self.panel._value_buttons = self.form.primary_buttons
        self.form_signature = None
        self.refresh()

    def _migrate_score_dialog(self):
        dialog = getattr(self.panel, "score_dialog", None)
        if dialog is None:
            return
        from .panel_layout import install_score_footer

        install_score_footer(self.panel, self.panel.review_splitter.parentWidget())
        del self.panel.score_dialog
        dialog.close()
        dialog.deleteLater()
        self.scores.close()
        self.scores.timer.deleteLater()
        self.scores = ScoreController(self.panel, self.owner)

    def install_labeled_review_action(self):
        if getattr(self, "labeled_action", None) is not None:
            return
        callback = self.panel._review_labeled_rows
        menu = self.panel.annotation_options_menu
        action = menu.addAction("Review labeled rows")
        action.setCheckable(True)
        action.triggered.connect(callback)
        self.labeled_action = action

    def targets(self):
        # Import commits the new dataset before rebuilding the table selection.
        signature = self.panel._dataset_table_signature
        if not signature or signature[1] != self.owner.STATE.dataset_generation:
            return ()
        return self.selection.ids

    def draft_count(self):
        """Count drafts by selection, including edits still in the active form."""
        count = len(self.drafts)
        if self.form and self.form.dirty and frozenset(self.form_targets) not in self.drafts:
            count += 1
        return count

    def palette_action(self, name):
        """Describe the action and its target using the same controls as the workspace."""
        panel, state = self.panel, self.owner.STATE
        if panel._csv_task_id or panel._pending_navigation or panel._batch_is_busy():
            return ReviewAction("Wait for the current review operation to finish.")
        if state.dataset is None or not panel.dataset_table.isVisible():
            return ReviewAction("Open a dataset in the candidate table first.")
        controls = {
            "filter_button": (panel.filter_button, ""),
            "next_btn": (panel.next_btn, "Alt+Right"),
            "prev_btn": (panel.prev_btn, "Alt+Left"),
            "next_unann_btn": (panel.next_unann_btn, ""),
            "save_button": (self.form.save_button, "Save"),
            "undo_btn": (panel.undo_btn, "Alt+Z"),
            "batch_mark_later_btn": (panel.batch_mark_later_btn, ""),
        }
        button, binding = controls[name]
        saving = name == "save_button"
        title = button.text() if saving else ""
        token = (id(panel), state.dataset_generation, title)
        scope = ""
        if saving or name == "batch_mark_later_btn":
            selected = panel._selected_table_entry_ids()
            if saving and (not selected or selected != self.targets()):
                return ReviewAction("Select the rows to annotate first.", title)
            if not saving and len(selected) < 2:
                return ReviewAction("Select at least two rows in the candidate table.")
            scope = f"{len(selected)} selected"
            token += (selected,)
        if not button.isVisible() or not button.isEnabled():
            reason = "Complete the annotation draft first." if saving else ""
            if name == "undo_btn":
                reason = button.toolTip()
            return ReviewAction(reason or "Unavailable in the current review.", title)
        if name == "undo_btn":
            token += (id(state.undo_history[-1]),)
        message = " · ".join(filter(None, (scope, _shortcut_label(panel, binding))))
        return ReviewAction(message, title, self.save if saving else button.click, token)

    def unsaved_entry_ids(self):
        """Return all candidate entry IDs with pending stashed or active form drafts."""
        ids = set()
        for targets, updates in self.drafts.items():
            if updates:
                ids.update(targets)
        if self.form is not None and self.form_targets and self.form.dirty:
            ids.update(self.form_targets)
        return frozenset(ids)

    def has_unsaved_drafts(self):
        return bool(self.unsaved_entry_ids())

    def _sync_draft_indicators(self):
        unsaved = self.unsaved_entry_ids()
        model = getattr(self.panel, "_dataset_model", None)
        if model is not None and hasattr(model, "set_draft_entry_ids"):
            model.set_draft_entry_ids(unsaved)
        refresh_indicator = getattr(self.panel, "_refresh_unsaved_indicator", None)
        if callable(refresh_indicator):
            refresh_indicator()

    def discard_drafts(self):
        """Explicitly discard all stashed and active annotation drafts."""
        self.drafts.clear()
        if self.form is not None:
            self.form.dirty.clear()
        self.form_targets = ()
        self.form_signature = None
        self.draft_store = self.owner.STATE.row_annotation_store
        self._sync_draft_indicators()

    def _collect_pending_drafts(self):
        pending = {}
        for targets, updates in self.drafts.items():
            if targets and updates:
                pending[frozenset(targets)] = dict(updates)
        if self.form is not None and self.form_targets and self.form.dirty:
            updates = self.form.updates()
            if updates:
                pending[frozenset(self.form_targets)] = dict(updates)
        return pending

    def save_all_drafts(self):
        """Validate and commit all pending single- and multi-target drafts."""
        if not self.has_unsaved_drafts():
            return True
        if self.panel._csv_task_id or self.panel._pending_navigation is not None:
            self.panel._show_error("Wait for the current save or load to finish before saving drafts.")
            return False
        state = self.owner.STATE
        store = state.row_annotation_store
        if store is None:
            self.panel._show_error("No active annotation store is available to save drafts.")
            return False
        try:
            pending = self._collect_pending_drafts()
        except ValueError as exc:
            self.panel._show_error(str(exc))
            return False
        if not pending:
            return True
        fields = validate_fields(
            copy.deepcopy(self.form.fields) if self.form is not None else self.owner._annotation_fields()
        )
        known = {field["name"] for field in fields}
        by_name = {field["name"]: field for field in fields}
        batches = []
        simulated = {}
        current_id = state.current_entry_id()
        for target_set, raw_updates in pending.items():
            targets = tuple(sorted(target_set))
            if set(raw_updates) - known:
                self.panel._show_error("Draft updates contain an unknown annotation field.")
                return False
            try:
                encoded = {
                    name: encode_value(by_name[name], decode_value(by_name[name], value))
                    for name, value in raw_updates.items()
                }
            except ValueError as exc:
                self.panel._show_error(str(exc))
                return False
            removing = clearing_choices(fields, encoded)
            on_displayed = targets == (current_id,)
            if (state.source_mode == "groups" and on_displayed
                    and not self.owner._verify_current_object_enabled(check_parents=True)):
                self.panel._show_error("The current group or its parent is hidden. Reload the group before saving.")
                return False
            incomplete = []
            for entry_id in targets:
                merged = dict(simulated.get(entry_id) if entry_id in simulated
                              else store.annotations_for(entry_id, refresh=False))
                for label, value in encoded.items():
                    if value is None:
                        merged.pop(label, None)
                    else:
                        merged[label] = value
                missing = missing_required(fields, merged)
                if missing and not removing:
                    incomplete.append((entry_id, missing))
                simulated[entry_id] = merged
            if incomplete:
                names = sorted({name for _entry, labels in incomplete for name in labels})
                self.panel._show_error(
                    f"Complete required fields for {len(incomplete)} candidate(s) before saving: {', '.join(names)}"
                )
                return False
            batches.append((target_set, targets, encoded, removing, on_displayed))

        self.panel._sync_to_state(update_directory=False, persist=False)
        entries_by_id = {entry.id: entry for entry in (state.all_entries or state.entries)}
        saved_entry_ids = []
        try:
            for target_set, targets, encoded, removing, on_displayed in batches:
                resolve_versions = None
                if not on_displayed and store.versioned:
                    batch_entries = {entry_id: entries_by_id[entry_id]
                                     for entry_id in targets if entry_id in entries_by_id}
                    if batch_entries:
                        resolve_versions = partial(
                            self.owner._observe_annotation_versions,
                            batch_entries,
                            self.owner._materialization_context(),
                        )
                result = self.owner.save_annotations(
                    store, targets, encoded, fields, resolve_versions=resolve_versions
                )
                if result.get("seq") is not None:
                    state.undo_history.append({
                        "mode": "batch",
                        "batch_seq": result["seq"],
                        "entry_ids": list(result["entry_ids"]),
                        "entry_id": current_id,
                    })
                    state.undo_history[:] = state.undo_history[-100:]
                    if not removing:
                        self.owner._clear_review_status_entries(result["entry_ids"])
                saved_entry_ids.extend(result["entry_ids"])
                self.drafts.pop(target_set, None)
        except Exception as exc:
            traceback.print_exc()
            self.panel._show_error(f"Could not save drafts: {exc}")
            self._sync_draft_indicators()
            return False

        self.owner._annotations_changed()
        active_fields = self.owner._annotation_fields()
        primary = active_fields[0]["name"]
        displayed = {}
        unique_saved = tuple(dict.fromkeys(saved_entry_ids))
        for entry_id in unique_saved:
            values = store.annotations_for(entry_id, refresh=False)
            displayed[entry_id] = values.get(primary, "")
            index = self.panel._entry_id_to_active_index.get(entry_id)
            if index is not None:
                if self.owner._reviewed(active_fields, values):
                    state.annotated_entry_ids.add(entry_id)
                    state.annotated_indices.add(index)
                else:
                    state.annotated_entry_ids.discard(entry_id)
                    state.annotated_indices.discard(index)
        model = getattr(self.panel, "_dataset_model", None)
        if model is not None:
            model.update_annotation_entries(displayed)
        self.panel._table_annotation_revision = store.revision(refresh=False)
        if self.form is not None:
            self.form.dirty.clear()
        self.drafts.clear()
        self.draft_store = store
        self.form_signature = None
        self.panel._schedule_state_save()
        self.panel._refresh_status()
        self._sync_draft_indicators()
        count = len(unique_saved)
        noun = "annotation" if count == 1 else "annotations"
        self.panel.status_label.set_transient(f"Saved {count} {noun}.")
        return True

    def _draft_changed(self):
        if not self.form.dirty:
            self.drafts.pop(frozenset(self.form_targets), None)
            self.form.hint_label.clear()
            self.form.hint_label.setToolTip("")
        self._refresh_actions()
        self._sync_draft_indicators()

    def _refresh_actions(self, targets=None):
        from .panel_layout import ensure_draft_label

        self.install_labeled_review_action()
        if targets is None:
            targets = self.targets()
        is_current = targets == (self.owner.STATE.current_entry_id(),)
        clearing = self.form.clearing_choices()
        selection = f"{len(targets):,} selected"
        if len(targets) == 1 and not is_current:
            index = self.panel._entry_id_to_active_index[targets[0]]
            row = self.panel._entries_by_id[targets[0]].row_number
            target = f"row {row}" if row is not None else f"candidate {index + 1}"
            selection = f"Selected {target}"
            text = f"Clear {target}" if clearing else f"Save {target}"
        elif clearing:
            text = "Save removal" if len(targets) == 1 else f"Clear for {len(targets):,} candidates"
        elif len(targets) > 1:
            text = f"Save {len(targets):,} candidates"
        else:
            text = "Save and next" if is_current and self.panel.auto_advance_cb.isChecked() else "Save"
        self.form.save_button.setText(text)
        self.form.save_button.setEnabled(self.form.can_save())
        count = self.draft_count()
        draft_ids = set().union(*self.drafts)
        if self.form.dirty:
            draft_ids.update(self.form_targets)
        self.panel._dataset_model.set_draft_entries(draft_ids)
        badge = ensure_draft_label(self.panel)
        badge.setVisible(count > 0)
        badge.setText("1 draft" if count == 1 else f"{count:,} drafts")
        if self.form.dirty:
            missing = [] if clearing else self.form.required_missing()
            message = "Required: " + ", ".join(name.replace("_", " ") for name in missing) if missing else "Not saved"
            self.form.hint_label.setText(message)
            self.form.hint_label.setToolTip(message)
        self.form.target_label.setText("Annotate the displayed candidate" if is_current else selection)
        self.form.update_choice_hints(is_current)
        self.panel.selection_label.setToolTip(
            "" if is_current else f"{selection}. Quick save is off. Use the Save button to apply changes."
        )
        self.panel.selection_label.setText(selection)
        self.panel.selection_label.setVisible(bool(targets) and not is_current)
        self.panel.comparison.update_selection(targets)
        self.labeled_action.setChecked(self.owner.STATE.cluster_scope.get("kind") == "labeled")
        self.labeled_action.setEnabled(bool(self.owner.STATE.all_entries and self.owner.STATE.row_annotation_store
                                            and not self.panel._csv_task_id))

    def refresh(self):
        if self.form is None:
            return
        if getattr(self.panel, "score_dialog", None) is not None:
            self.rebuild_form()
            return
        state = self.owner.STATE
        if self.draft_store is not state.row_annotation_store:
            if self.draft_store is None or not self.has_unsaved_drafts():
                self.drafts.clear()
                self.form_targets = ()
                self.form_signature = None
                self.form.dirty.clear()
                self.draft_store = state.row_annotation_store
        busy = self.panel._csv_task_kind in {"annotations", "annotation_undo"}
        targets = self.targets()
        current = state.current_entry_id()
        ready = bool(state.entries and targets) and not self.panel._filter_empty and self.panel._pending_navigation is None
        self.form.setEnabled(ready and not busy)
        signature = (state.dataset_generation, state.annotation_generation, current, self.selection.revision)
        if ready and not busy and signature != self.form_signature:
            if self.form_targets and self.form.dirty:
                self.drafts[frozenset(self.form_targets)] = self.form.updates()
            self.form_targets = targets
            store = state.row_annotation_store
            values = {entry_id: store.annotations_for(entry_id, refresh=False) for entry_id in targets} if store is not None else {}
            first = values.get(targets[0], {})
            common, mixed = {}, set()
            for field in self.form.fields:
                name = field["name"]
                value = first.get(name)
                if all(values.get(entry_id, {}).get(name) == value for entry_id in targets):
                    common[name] = value
                else:
                    mixed.add(name)
            required_filled = {field["name"]: all(not missing_required([field], values.get(entry_id, {})) for entry_id in targets)
                               for field in self.form.fields if field["required"]}
            self.form.load_annotations(common, mixed, self.drafts.get(frozenset(targets)), required_filled=required_filled)
            self.form_signature = signature
        self._refresh_actions(targets)
        self._sync_draft_indicators()
        self.scores.refresh(max(1, len(targets)))

    def quick_label(self, value):
        if not self.form.isEnabled():
            return
        field = self.form.fields[0]
        if field["type"] == "multiple":
            selected = list(self.form.values[field["name"]])
            selected.remove(value) if value in selected else selected.append(value)
            self.form.set_value(field, selected, dirty=True)
            return
        self.form.set_value(field, value, dirty=True)

    def _field_clicked(self, name, value, *, quick=False):
        if not self.form.isEnabled():
            return
        field = next(item for item in self.form.fields if item["name"] == name)
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        self.form.set_value(field, value, dirty=True)
        if modifiers & QtCore.Qt.ShiftModifier:
            return
        if value and modifiers & QtCore.Qt.ControlModifier:
            self._advance_clicked()
            return
        if (field["type"] == "single"
                and (quick or self.panel.save_on_label_click_cb.isChecked())
                and self.form.can_save()):
            self.save(quick=True, stay=not value or field is not self.form.fields[0])

    def _advance_clicked(self):
        self.save(quick=True, force_advance=True)

    def quick_digit(self, digit):
        field = self.form.fields[0]
        values = field["values"]
        if 1 <= digit <= len(values):
            value = values[digit - 1]
            if field["type"] == "single":
                current = self.form.values[field["name"]]
                self._field_clicked(field["name"], "" if value == current else value, quick=True)
            else:
                self.quick_label(value)

    def save(self, quick=False, force_advance=False, stay=False):
        if self.panel._csv_task_id:
            self.panel.status_label.setText(
                "Saving the current annotation; wait for it to finish before saving again."
                if self.panel._csv_task_kind in {"annotations", "annotation_undo"}
                else "Wait for the current candidate to finish loading."
            )
            return
        if self.panel._pending_navigation is not None:
            self.panel.status_label.setText("Wait for the current candidate to finish loading.")
            return
        if not self.form.isEnabled():
            self.panel.status_label.setText("Select a candidate to annotate before saving.")
            return
        targets = self.targets()
        if not targets or targets != self.form_targets or self.owner.STATE.row_annotation_store is None:
            return
        on_displayed_candidate = targets == (self.owner.STATE.current_entry_id(),)
        if quick and not on_displayed_candidate:
            return
        if not self.form.can_save():
            if self.form.dirty:
                self.panel._show_error("Complete the required annotation fields before saving.")
            return
        self.panel._sync_to_state(update_directory=False, persist=False)
        if (self.owner.STATE.source_mode == "groups" and on_displayed_candidate
                and not self.owner._verify_current_object_enabled(check_parents=True)):
            self.panel._show_error("The current group or its parent is hidden. Reload the group before saving.")
            return
        try:
            updates = self.form.updates()
        except ValueError as exc:
            self.panel._show_error(str(exc))
            return
        clearing = self.form.clearing_choices()
        self.pending = {"store": self.owner.STATE.row_annotation_store, "targets": targets,
                        "current": self.owner.STATE.current_entry_id(), "undo": False,
                        "advance": on_displayed_candidate and not stay and not clearing, "updates": updates,
                        "clearing": clearing,
                        "on_displayed_candidate": on_displayed_candidate,
                        "force_advance": bool(force_advance),
                        "fields": copy.deepcopy(self.form.fields)}
        store = self.pending["store"]
        arguments = {"store": store, "entry_ids": targets, "updates": updates,
                     "fields": self.pending["fields"]}
        if not on_displayed_candidate and store.versioned:
            entries = {entry_id: self.owner.STATE.entries[self.panel._entry_id_to_active_index[entry_id]]
                       for entry_id in targets}
            arguments["resolve_versions"] = partial(
                self.owner._observe_annotation_versions, entries, self.owner._materialization_context()
            )
        self.panel._start_csv_task("annotations", self.owner.save_annotations,
                                  {"source": self.owner._active_source_reference()}, worker_arguments=arguments)
        self.refresh()

    def undo(self):
        history = self.owner.STATE.undo_history
        if self.panel._csv_task_id or not history or history[-1].get("mode") != "batch":
            return False
        entry = history[-1]
        self.pending = {"store": self.owner.STATE.row_annotation_store, "targets": tuple(entry["entry_ids"]),
                        "current": self.owner.STATE.current_entry_id(), "undo": True, "advance": False,
                        "undo_record": entry}
        self.panel._start_csv_task("annotation_undo", self.owner.undo_annotations,
                                  {"source": self.owner._active_source_reference()}, worker_arguments={
                                      "store": self.pending["store"], "sequence": entry["batch_seq"]})
        self.refresh()
        return True

    def complete(self, result, error):
        pending, self.pending = self.pending, None
        self.panel._clear_csv_task()
        if error is not None:
            traceback.print_exception(type(error), error, error.__traceback__)
            self.panel._show_error(f"Could not save annotations: {error}")
            self.panel._refresh_status()
            return
        state = self.owner.STATE
        if pending["store"] is not state.row_annotation_store:
            self.panel.status_label.setText("Saved annotations to the previous dataset.")
            return
        if pending["undo"]:
            state.undo_history.remove(pending["undo_record"])
        elif result.get("seq") is not None:
            state.undo_history.append({"mode": "batch", "batch_seq": result["seq"],
                                       "entry_ids": list(result["entry_ids"]), "entry_id": pending["current"]})
            state.undo_history[:] = state.undo_history[-100:]
            # A completed quality annotation is no longer a deferred triage item.
            if not pending["clearing"]:
                self.owner._clear_review_status_entries(result["entry_ids"])
        self.owner._annotations_changed()
        fields = self.owner._annotation_fields()
        primary = fields[0]["name"]
        displayed = {}
        for entry_id in result["entry_ids"]:
            values = state.row_annotation_store.annotations_for(entry_id, refresh=False)
            displayed[entry_id] = values.get(primary, "")
            index = self.panel._entry_id_to_active_index.get(entry_id)
            if index is not None:
                if self.owner._reviewed(fields, values):
                    state.annotated_entry_ids.add(entry_id)
                    state.annotated_indices.add(index)
                else:
                    state.annotated_entry_ids.discard(entry_id)
                    state.annotated_indices.discard(index)
        self.panel._dataset_model.update_annotation_entries(displayed)
        self.panel._table_annotation_revision = state.row_annotation_store.revision(refresh=False)
        self.form.dirty.clear()
        self.drafts.pop(frozenset(pending["targets"]), None)
        if not self.has_unsaved_drafts():
            self.draft_store = state.row_annotation_store
        self.form_signature = None
        self.panel._schedule_state_save()
        self.panel._refresh_status()
        self._sync_draft_indicators()
        count = len(result["entry_ids"])
        action = "Undid" if pending["undo"] else ("Cleared" if pending["clearing"] else "Saved")
        noun = "annotation" if count == 1 else "annotations"
        self.panel.status_label.set_transient(f"{action} {count} {noun}.")
        if pending.get("on_displayed_candidate", pending["advance"]) and state.current_entry_id() == pending["current"]:
            primary = pending["fields"][0]
            value = pending["updates"].get(primary["name"])
            if primary["type"] == "single" and value:
                entry = state.current_entry()
                context = {"object": state.current_object, "file": state.current_file(),
                           "index": str(state.index), "count": str(len(state.files)),
                           "entry_id": entry.id, "row_number": str(entry.row_number or ""),
                           "label": primary["name"], "value": value}
                self.owner._run_pymol_commands(state.bucket_cmds.get(value, ""), context)
        if pending["advance"] and (pending.get("force_advance") or self.panel.auto_advance_cb.isChecked()) and state.current_entry_id() == pending["current"]:
            self.panel._next()

    def configure_fields(self):
        if self.panel._csv_task_kind in {"annotations", "annotation_undo"}:
            return
        dialog = AnnotationFieldsDialog(self.owner._annotation_fields(), self.panel)
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        self.owner.STATE.annotation_fields = dialog.result_fields
        self.owner.STATE.label_name = dialog.result_fields[0]["name"]
        self.owner.STATE.values_text = ",".join(dialog.result_fields[0]["values"])
        self.panel._sync_from_state()
        self.panel._rebuild_value_controls(sync_to_state=False)
        self.owner._rescan_annotated_indices(refresh=False)
        self.panel._save_ui_state()
        self.panel._refresh_status()

    def close(self):
        self.scores.close()
