# PymolPlugins User-Centered UX Playbook & Evaluation Protocol

This handbook translates first-principles Human–Computer Interaction (HCI) theory into concrete engineering contracts for every Qt workspace and command in `pymolplugins/`. It complements `docs/ui_design_guidelines.md` (visual tokens, contrast, and layout laws) and pairs directly with the automated interaction guardrails in `tests/architecture/test_ux_interactions.py`.

---

## 1. Core HCI/UX Pillars Mapped to `pymolplugins`

### Pillar 1 — Interaction, Efficiency & Flow

| UX Principle | Concrete Mapping in `pymolplugins` | Shared Primitive / Entry Point |
|---|---|---|
| **Direct Manipulation** | Keep PyMOL's 3D viewport live while inspecting, filtering, and comparing structures; controls act immediately on visible molecular objects. | Modeless panels (`setModal(False)`), `CompareScene`, `ViewLayers` |
| **Accelerators** | Single-key rating/navigation shortcuts (`J`/`K`, digit hotkeys) and keycap badges let experienced structural biologists triage hundreds of designs without leaving the keyboard. | `shortcut_keycap()`, `navigation/qt_keys.py`, `core/key_bindings.py` |
| **Command Palette** | Fuzzy-searchable action launcher unifying workspaces, view presets, and tools behind one memorable trigger. | `Ctrl+Shift+P` / PyMOL command `pp_palette` (`host/command_palette.py`) |
| **Keyboard-First** | Every review loop supports full keyboard navigation (`Tab`, arrow/hotkey traversal, `Enter` commit, `Esc` cancel) without mouse round-trips. | `InlineJumpBadge`, `ShortcutCheatSheetDialog`, `navigation/qt_keys.py` |
| **Contextual Actions** | Surface selection-dependent bulk actions only when relevant items are active (`#contextualBatchBar`), avoiding permanently cluttered toolbars. | `panel_style.py` (`QFrame#contextualBatchBar`, `role="actionLink"`) |
| **In-Place Editing** | Turn static position indicators into direct jump inputs on click instead of spawning modal "Go to..." dialogs. | `InlineJumpBadge` (`pymolplugins/ui/ux_widgets.py`) |
| **Inline Validation** | Validate PyMOL selection strings, candidate indices, and paths as the user types—marking invalid fields visually and via tooltip/accessibility without modal interrupts. | `set_inline_validity()` (`pymolplugins/ui/interactions.py`) |
| **Batch Actions** | Execute multi-structure operations through previewable plans with clear per-item progress and cancellation. | `targets/batch_plan.py`, `targets/batch_widgets.py`, `CollectionDialog` |
| **Smart Defaults** | Pre-populate safe non-destructive defaults (e.g., `Cancel` default on destructive confirmations, current candidate index pre-selected in `InlineJumpBadge`). | `confirm_destructive()`, `InlineJumpBadge.begin_edit()` |
| **Focus Management** | Restore keyboard focus inside a panel only when its window is active and focus belonged to that panel—never stealing focus from the PyMOL 3D viewport or console. | `safe_restore_focus()` (`pymolplugins/ui/interactions.py`) |
| **Master–Detail** | Pair scrollable candidate/sample lists with persistent right/bottom inspection panes separated by visible, geometry-persisted splitters. | `CollectionDialog`, `StructureAnnotatorPanel`, `QSplitter::handle` |

---

### Pillar 2 — Cognition & Information Architecture

| UX Principle | Concrete Mapping in `pymolplugins` | Shared Primitive / Entry Point |
|---|---|---|
| **Cognitive Load** | Keep working memory focused on 3D structural judgment (clashes, pocket fit, H-bonds) by surfacing active filters/modes externally rather than forcing mental tracking. | `ActiveModeChipBar`, `ScopeBadge`, `InlineFeedbackBar` |
| **Progressive Disclosure** | Hide secondary parameters (SSH tuning, clustering options, advanced display flags) inside expandable groups until needed. | `CollapsibleSection` (`pymolplugins/ui/collapsible.py`) |
| **Information Hierarchy** | Separate primary title (`15pt`), section headers (`12pt`), metrics (`13pt`), body (`10pt`), and muted captions (`9pt`), paired with 3-tier button roles (`primary` / secondary / `quiet` / `danger`). | `FONT_SIZE_PT`, `panel_style.py` |
| **Chunking** | Group controls by scientific intent (Source, Filters, Scores, Review Decision, Export) on the 4px spatial grid (`SPACING`) with subtle `1px` dividers instead of nested cards. | `SPACING`, `QGroupBox`, `card()` |
| **Choice Overload** | Constrain visible top-level actions to the active task; fold infrequent utilities into menus or the Command Palette. | `CollapsibleSection`, `QToolButton` menus, `pp_palette` |
| **Context Switching & Preservation** | Preserve splitter sizes, review filters, and form selections via `QSettings`; keep read-only tables scrollable while background jobs run. | `QSettings` persistence, selective busy-state disabling |
| **Spatial Memory** | Maintain stable anchor positions for primary CTAs, progress bars, and tab headers (`ShowPresetsDialog.scope_stack`, `InlineFeedbackBar`) so muscle memory never breaks. | `InlineFeedbackBar`, fixed-height `QStackedWidget` |
| **Information Density** | Use compact padding in scientific score tables (`#candidateScores`) and `ElidedLabel` for long `.cif`/`.pdb` paths so critical metrics fit without horizontal sprawl. | `ElidedLabel`, compact table styling in `panel_style.py` |
| **Interaction Cost** | Minimize clicks and pointer travel for high-frequency actions: 1-click chip dismissal (`ActiveModeChipBar`), 1-click inline jump (`InlineJumpBadge`), 1-click transient Undo (`InlineFeedbackBar`). | `ux_widgets.py`, `InlineFeedbackBar.show_transient()` |

---

### Pillar 3 — Mental Models & Discoverability

| UX Principle | Concrete Mapping in `pymolplugins` | Shared Primitive / Entry Point |
|---|---|---|
| **Mental Model** | Align UI terminology and workflow stages with structural biology practice (dataset → filter/triage → 3D inspection → decision/export) rather than internal implementation classes. | Workspace labels, `docs/annotation_fields_and_score_guidance.md` |
| **Affordance** | Interactive controls communicate clickability and draggability cleanly: `PointingHandCursor` on jump badges and mode chips, visible splitter grips, distinct button borders. | `InlineJumpBadge`, `ActiveModeChipBar`, `QSplitter::handle` |
| **Signifier** | Removable chips append explicit `×`, invalid fields acquire error border + tint (`invalid='true'`), and scope pills color-code `object` / `multi` / `scene`. | `panel_style.py` QSS rules, `ScopeBadge`, `ActiveModeChipBar` |
| **Discoverability** | Surface hidden keyboard power via the modeless `?` shortcut cheat sheet, keycap icons, tooltips, and searchable Command Palette. | `ShortcutCheatSheetDialog`, `shortcut_keycap()`, `pp_palette` |
| **Mapping** | Match control layout and direction to mental sequence (previous/position/next left-to-right; scope header directly above the tabs it governs). | `InlineJumpBadge` in nav strips, `ShowPresetsDialog` header |
| **Conceptual Model** | Clearly distinguish read-only 3D view adjustments (display layers, presets) from persisted dataset mutations (annotation saves, file deletion). | `ViewLayers` vs review save / `confirm_destructive()` |
| **Information Scent** | Use explicit, target-naming labels (`"Jump to candidate number"`, `"Click to clear ..."`, `"Delete Collection"`) instead of vague prompts (`"OK"`, `"Advanced"`). | Explicit labels and accessible names in `ux_widgets.py` & `interactions.py` |
| **Recognition over Recall** | Show active filters as visible chips, show available hotkeys in `ShortcutCheatSheetDialog`, and list commands dynamically in Command Palette so users recognize rather than memorize syntax. | `ActiveModeChipBar`, `ShortcutCheatSheetDialog`, `pp_palette` |

---

### Pillar 4 — Feedback, Responsiveness & Stability

| UX Principle | Concrete Mapping in `pymolplugins` | Shared Primitive / Entry Point |
|---|---|---|
| **Visibility of System Status** | Always communicate current position (`12 / 240`), active filters/modes, background job state, and completion results in predictable locations. | `InlineJumpBadge`, `ActiveModeChipBar`, `InlineFeedbackBar` |
| **Perceived Performance** | Keep UI thread responsive under the ~400ms Doherty threshold by offloading remote SSH, clustering, PLIP, and batch renders to background workers with immediate visual acknowledgment. | `worker/`, `ui/view_jobs.py`, `InlineFeedbackBar` |
| **Microinteraction** | Acknowledge fast state changes with brief, non-intrusive transient feedback (`show_transient`) optionally paired with a single-click follow-up action (e.g., `"Undo"`). | `InlineFeedbackBar.show_transient()` |
| **Determinate vs Indeterminate Progress** | Use `set_determinate_progress(current, total)` whenever item count is known (batch runs, exports, dataset scans); reserve `set_busy(..., indeterminate=True)` strictly for unbounded waits (SSH handshake, remote solver startup). | `InlineFeedbackBar.set_determinate_progress()` vs `set_busy()` |
| **Non-Blocking Feedback** | Report recoverable validation and I/O errors inside `ErrorBanner` and routine status in `StatusLabel` rather than freezing PyMOL with modal `QMessageBox.warning`. | `ErrorBanner`, `StatusLabel`, `show_non_modal_info()` |
| **Layout Stability** | Pre-reserve vertical space for progress bars, status text, and action/cancel buttons via `sizePolicy.setRetainSizeWhenHidden(True)` and font-scaled `minimumHeight` so state transitions produce **0 px vertical layout shift**. | `InlineFeedbackBar._sync_reserved_metrics()` |
| **Interruptibility** | Long-running operations expose a clear `Cancel` / `Stop` trigger inside `InlineFeedbackBar` without disabling read-only inspection controls. | `InlineFeedbackBar.cancel_button`, `BatchPage.stop_button` |

---

### Pillar 5 — Agency, Safety & Error Tolerance

| UX Principle | Concrete Mapping in `pymolplugins` | Shared Primitive / Entry Point |
|---|---|---|
| **User Agency** | Users control when to jump, filter, cancel jobs, or switch focus; background completions never yank focus away from PyMOL's 3D canvas or overwrite scroll position. | `safe_restore_focus()`, `install_wheel_guard()` |
| **Reversibility** | Prefer reversible actions (transient `"Undo"` link in `InlineFeedbackBar`, `"恢复原场景"` scene restore) over confirmation dialogs wherever undo is cheap. | `InlineFeedbackBar.show_transient(action_text="Undo", ...)` |
| **Forgiving Design** | Pressing `Esc` or clicking away (`FocusOut`) cancels in-place edits cleanly; wheel events over unfocused combo/spin controls scroll the container instead of mutating parameters. | `InlineJumpBadge.eventFilter()`, `install_wheel_guard()` |
| **Error Prevention & Recovery** | Catch invalid input live via `set_inline_validity()` before submission; keep invalid text editable so the user fixes a typo in place instead of retyping from scratch. | `set_inline_validity()`, `InlineJumpBadge._validate_text()` |
| **Anti-Mode-Error** | Display active filter/triage/scope states prominently with high-contrast badges and one-click removal chips so users never mistake a filtered subset or single-object scope for the full scene. | `ActiveModeChipBar`, `ScopeBadge` |
| **Modeless Interaction** | Reference sheets, filter dialogs, and help boxes are strictly non-modal (`isModal() == False`) so structures can be rotated, zoomed, and measured concurrently. | `ShortcutCheatSheetDialog`, `show_non_modal_info()`, `filter_dialog` |
| **Destructive Action Safeguards** | Gate irreversible deletions behind `confirm_destructive()`, which renders an explicit action verb (`DestructiveRole`) and sets `Cancel` as both the default and escape button. | `confirm_destructive()` (`pymolplugins/ui/interactions.py`) |
| **Safe Exploration** | Users can inspect presets, open the shortcut sheet (`?`), type into jump/filter boxes, and dismiss errors freely knowing no irreversible side effect occurs silently. | Modeless dialogs, `ErrorBanner.dismiss_button`, non-destructive previews |

---

## 2. Structural-Biology UX Evaluation Protocol

Use these five standardized tasks during manual usability sessions, PR reviews, and pre-release audits. Each task pairs a **Task Analysis** and **Cognitive Walkthrough** with quantitative targets and the exact automated tests enforcing its underlying invariants.

### Cognitive Walkthrough Rubric (Applied to Every Step)
For each step in a task, the evaluator checks four questions:
1. **Intent**: Will a structural biologist naturally form the right subgoal here?
2. **Visibility**: Is the control, chip, or command visibly available (or discoverable via `?` / `Ctrl+Shift+P`)?
3. **Association**: Does the label, tone, cursor, or icon clearly signify it achieves the subgoal?
4. **Feedback**: After acting, does the interface confirm progress without shifting layout or blocking the 3D scene?

---

### Task 1 — High-Throughput Candidate Annotation & In-Place Jump Triage
- **Scenario**: A user reviews a 300-structure binder dataset in Structure Annotator with an active score filter, jumps directly to candidate `#142`, records a decision via keyboard, notices a misclick, and reverses it while inspecting the active site in PyMOL.
- **Task Analysis**:
  1. Confirm active filter state at a glance in `ActiveModeChipBar` (anti-mode-error).
  2. Click `InlineJumpBadge` (`12 / 300`), type `142`, press `Enter` (or press `Esc` if changing mind).
  3. Record review label via hotkey and observe transient `"Saved"` feedback + `"Undo"` link in `InlineFeedbackBar`.
  4. Click `"Undo"` to reverse the misclick; optionally click a chip's `×` in `ActiveModeChipBar` to clear the active filter.
- **Cognitive Walkthrough Checkpoints**:
  - `InlineJumpBadge` displays `PointingHandCursor` and tooltip `"Click to jump directly to a candidate number"`.
  - Out-of-range input (`999` or `abc`) marks `invalid="true"` with range hint and blocks emission without popping a modal alert.
  - Transient `"Saved"` + `"Undo"` causes **0 px** vertical shift of the score table or buttons.
- **Measurable Targets**:
  - **Time on Task**: ≤ 12 s (novice), ≤ 5 s (expert)
  - **Task Success Rate**: ≥ 95% unassisted
  - **Error Rate**: ≤ 5% recoverable input errors; **0%** unrecovered mis-annotations
  - **Learnability**: Novice discovers in-place jump & chip dismissal on first or second attempt (≤ 1 hint)
  - **Expert Efficiency**: ≤ 4 keystrokes to jump + annotate without touching menus
- **Automated Enforcement**:
  - `tests/architecture/test_ux_interactions.py::TestUXWidgets::test_active_mode_chip_bar_lifecycle_and_clear_callback`
  - `tests/architecture/test_ux_interactions.py::TestUXWidgets::test_inline_jump_badge_valid_invalid_and_escape_flow`
  - `tests/architecture/test_ux_interactions.py::TestInlineFeedbackBarUX::test_transient_action_and_zero_vertical_shift_across_all_states`

---

### Task 2 — Cross-Workspace Command Launch & Modeless Shortcut Discovery
- **Scenario**: While rotating a protein–ligand complex in PyMOL, the user needs to recall review hotkeys and launch a secondary workspace (e.g., Show Presets or Structure Collections) without losing 3D camera control.
- **Task Analysis**:
  1. Press `?` to open `ShortcutCheatSheetDialog` and scan grouped hotkeys while continuing to rotate the 3D molecule.
  2. Press `Esc` or `?` to dismiss the cheat sheet cleanly.
  3. Trigger the Command Palette (`Ctrl+Shift+P` or `pp_palette`), type a partial workspace/action name, and press `Enter`.
- **Cognitive Walkthrough Checkpoints**:
  - Cheat sheet subtitle explicitly states it is modeless; PyMOL viewport remains interactive.
  - Dismissing with either `Esc` or `?` restores uninterrupted review without stealing focus from unrelated windows.
  - Command Palette ranks matching commands by recognition rather than requiring memorized `pp_*` CLI names.
- **Measurable Targets**:
  - **Time on Task**: ≤ 8 s (novice), ≤ 3 s (expert)
  - **Task Success Rate**: ≥ 95%
  - **Error Rate**: ≤ 5% wrong command invocations; **0%** viewport lockups
  - **Learnability**: First-time user locates ≥ 3 hotkeys within 15 s using `?`
  - **Expert Efficiency**: ≤ 2 s from `Ctrl+Shift+P` to target workspace open
- **Automated Enforcement**:
  - `tests/architecture/test_ux_interactions.py::TestUXWidgets::test_shortcut_cheat_sheet_is_non_modal_and_closes_on_escape_or_question`
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_show_non_modal_info_does_not_block_viewport`
  - *(Coordinator integration hook in `test_ux_interactions.py` for 8A Command Palette end-to-end assertions)*

---

### Task 3 — Scope-Safe Visual Styling Without Mode Error or Scroll Hijacking
- **Scenario**: A user switches between Single Object, Multi-Object, and Whole Scene tabs in `ShowPresetsDialog` while scrolling through appearance options with a mouse wheel.
- **Task Analysis**:
  1. Inspect `ScopeBadge` before applying a preset to verify whether the action affects one object (`object`), a group (`multi`), or the entire scene (`scene`).
  2. Scroll vertically over combo/spin controls without clicking into them.
  3. Switch tabs and verify the tab strip and header remain vertically stationary.
- **Cognitive Walkthrough Checkpoints**:
  - `ScopeBadge` changes both label and WCAG-AA-compliant semantic tone across tabs.
  - Wheel events over unfocused `QComboBox` / `QSpinBox` forward to the enclosing `QScrollArea` without silently mutating values.
  - Switching scope tabs yields **0 px** vertical jump of the tab bar.
- **Measurable Targets**:
  - **Time on Task**: ≤ 15 s (novice), ≤ 6 s (expert)
  - **Task Success Rate**: ≥ 98%
  - **Error Rate**: **0%** unintended whole-scene overrides (mode errors); **0%** accidental scroll-wheel parameter changes
  - **Learnability**: User correctly identifies active edit scope on first glance (100% accuracy)
  - **Expert Efficiency**: ≤ 2 clicks from tab switch to applied preset
- **Automated Enforcement**:
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_show_presets_scope_badge_and_zero_tab_layout_shift`
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_wheel_guard_prevents_scroll_hijacking_and_forwards_to_scroll_area`
  - `tests/architecture/test_ui_design_system.py::TestDesignTokensAndContrast::test_wcag_aa_contrast_light_and_dark`

---

### Task 4 — Batch Selection Validation, Determinate Progress & Safe Interruption
- **Scenario**: A user enters a PyMOL selection expression for a 40-structure batch job, catches a syntax typo inline, starts execution, tracks determinate `i / 40` progress, and cancels cleanly if an early structure reveals wrong alignment parameters.
- **Task Analysis**:
  1. Enter selection/command input; observe live inline invalid styling (`invalid="true"`) + tooltip when syntax is malformed, and automatic restoration of the original tooltip once corrected.
  2. Start the batch job; verify `InlineFeedbackBar` displays determinate progress (`set_determinate_progress(i, 40)`) and a visible `Cancel`/`Stop` button with **0 px** layout shift.
  3. Click `Cancel` mid-run (or let the job finish while rotating PyMOL's 3D viewport) and verify focus is restored safely only if the panel window is still active.
- **Cognitive Walkthrough Checkpoints**:
  - Validation feedback is non-blocking; the user can fix the expression immediately in the same field.
  - Determinate progress communicates exact remaining work (`i / N`) rather than an ambiguous spinner.
  - Job completion does not hijack keyboard focus if the user clicked into PyMOL's 3D viewport or command line.
- **Measurable Targets**:
  - **Time on Task**: ≤ 25 s setup + start (novice), ≤ 10 s (expert); ≤ 1 s to interrupt once user decides to stop
  - **Task Success Rate**: ≥ 95%
  - **Error Rate**: ≤ 5% invalid-syntax submissions reaching worker backend (caught inline first)
  - **Learnability**: User corrects malformed selection on first retry using inline tooltip alone
  - **Expert Efficiency**: Zero modal error popups during edit-fix-run iteration
- **Automated Enforcement**:
  - `tests/architecture/test_ux_interactions.py::TestInteractionHelpersUX::test_set_inline_validity_toggles_state_and_restores_tooltip`
  - `tests/architecture/test_ux_interactions.py::TestInlineFeedbackBarUX::test_transient_action_and_zero_vertical_shift_across_all_states`
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_safe_restore_focus_never_steals_and_handles_docked_ejection`
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_batch_page_zero_shift_footer`

---

### Task 5 — Safe Destructive Cleanup, Non-Blocking Recovery & Layout Persistence
- **Scenario**: In Structure Collections, a user deletes an obsolete collection, hits a recoverable export error (e.g., unwritable directory), adjusts the master–detail splitter, and reopens the workspace later.
- **Task Analysis**:
  1. Trigger a destructive delete action (`role="danger"`); read the explicit confirmation dialog (`confirm_destructive`) and observe that `Cancel` is the default/escape button while the confirm button names the exact destructive verb.
  2. Trigger a recoverable validation/export error and inspect the inline `ErrorBanner` without freezing PyMOL's 3D viewport; dismiss it with `×`.
  3. While a background export runs, continue scrolling the sample list (read-only inspection stays enabled); close and reopen the panel to confirm splitter geometry persisted.
- **Cognitive Walkthrough Checkpoints**:
  - Pressing `Enter` or `Esc` accidentally in `confirm_destructive` cancels safely instead of deleting data.
  - `ErrorBanner` displays actionable error text inline and never stacks modal warning dialogs.
  - Master–detail proportions persist via `QSettings` so spatial memory is preserved across sessions.
- **Measurable Targets**:
  - **Time on Task**: ≤ 20 s (novice), ≤ 8 s (expert)
  - **Task Success Rate**: ≥ 98%
  - **Error Rate**: **0%** accidental deletions via Enter/Esc reflex; **0%** lost layout geometry on reopen
  - **Learnability**: 100% of users distinguish primary CTA, danger action, and quiet restore on first inspection
  - **Expert Efficiency**: Recoverable errors dismissed in 1 click without dismissing modal stacks
- **Automated Enforcement**:
  - `tests/architecture/test_ux_interactions.py::TestInteractionHelpersUX::test_confirm_destructive_uses_explicit_verb_and_safe_cancel_default`
  - `tests/architecture/test_ui_design_system.py::TestLiveQtAntiPatternGuards::test_collections_dialog_hierarchy_inline_error_busy_scroll_and_splitter_roundtrip`

---

## 3. Running Automated UX & Architecture Verification Gates

Run the full offscreen verification suite before merging any UI or interaction change:

```bash
QT_QPA_PLATFORM=offscreen D:/Softwares/Pymol3.1/python.exe -m unittest -v \
  tests/architecture/test_ux_interactions.py \
  tests/architecture/test_layer_boundaries.py \
  tests/architecture/test_ui_design_system.py
```

### Release Gate Checklist
- [ ] All automated tests in `test_ux_interactions.py`, `test_ui_design_system.py`, and `test_layer_boundaries.py` pass with zero skips under `QT_QPA_PLATFORM=offscreen`.
- [ ] Zero raw `#rrggbb` / `#rgb` hex color literals outside `pymolplugins/ui/tokens.py`.
- [ ] `pymolplugins/ui/ux_widgets.py` maintains strict Layer-1/shared-UI isolation (zero imports of Layer-2 workspaces).
- [ ] Any new workspace interaction maps to at least one of the 5 tasks above or adds a new walkthrough scenario + automated assertion.
