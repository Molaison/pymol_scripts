# PymolPlugins UI/UX Design Constitution & Engineering Specification

This document defines the first-principles UI/UX architecture governing every Qt workspace and dialog under `pymolplugins/`. All new UI code and refactors must follow this specification; its core invariants are enforced automatically by `tests/architecture/test_ui_design_system.py`.

---

## 1. First-Principles Interaction Laws

1. **Fitts's Law** — Primary and frequent actions receive generous hit targets (`HIT_TARGET["primary_min_height"] >= 32px`, `HIT_TARGET["icon_button"] >= 34px`, `HIT_TARGET["control_min_height"] >= 28px`) and sit in predictable edge/footer anchors.
2. **Hick's Law** — Keep top-level choices scannable; group advanced/secondary configuration inside `CollapsibleSection` or secondary menus instead of flat button walls.
3. **Gestalt Proximity, Similarity & Figure-Ground** — Separate groups on a strict **4px spatial grid** (`SPACING = {xs:4, sm:8, md:12, lg:16, xl:20}`). Establish 3-tier surface elevation (`surface_canvas` → `surface_elevated` → `surface_sunken`) without nested card-in-card wrappers.
4. **Visual Hierarchy (3-Tier Button Roles)** — Every workspace footer or action strip must distinguish:
   - `role="primary"` — single highest-priority commit/run action (`accent_bg` fill).
   - Default (secondary) — routine workspace actions (`surface_elevated` + `border_default`).
   - `role="quiet"` — tertiary/dismiss/cancel/restore actions (borderless text button).
   - `role="danger"` — destructive actions (`danger_fg` / `danger_bg` semantic tokens).
5. **Doherty Threshold (< 400ms) & Zero-Shift Feedback** — Operations over ~400ms must run asynchronously and surface progress inside a pre-reserved `InlineFeedbackBar` so starting/stopping background work never shifts layout geometry.
6. **Direct Manipulation & Modelessness** — PyMOL plugins are companion inspectors for an active 3D viewport. Inspection/filtering/help windows must be modeless (`setModal(False)` or `show_non_modal_info`) so the 3D scene remains interactive.
7. **Recognition Over Recall & Information Scent** — Labels must describe exact targets and consequences (`"SSH login program"`, `"Fields"`, `"Resolution note"`), never opaque labels (`"Advanced"`, `"Details"`).
8. **Postel's Law & Safe Error Recovery** — Validate inputs gracefully and report recoverable errors inline via `ErrorBanner` instead of blocking modal popups.

---

## 2. Two-Tier Design Token System (`pymolplugins/ui/tokens.py`)

Hardcoded `#rrggbb` hex literals and regex-based dark-mode string substitutions are **prohibited** in Qt UI modules.

### Primitive Tokens
- **Spatial Grid (`SPACING`)**: `xs=4`, `sm=8`, `md=12`, `lg=16`, `xl=20`.
- **Corner Radius (`RADIUS`)**: `sm=3`, `md=4`, `lg=6`, `pill=10`.
- **Typography Scale (`FONT_SIZE_PT` / `FONT_SIZE_MAC_PX`)**: `caption=9`, `body=10`, `section=12`, `metric=13`, `title=15`.
- **Hit Targets (`HIT_TARGET`)**: `compact_min_height=24`, `control_min_height=28`, `primary_min_height=32`, `icon_button=34`, `splitter_handle=8`, `feedback_bar_min_height=28`.

### Semantic Tokens (`ThemeTokens`)
Defined identically for `LIGHT_THEME` and `DARK_THEME`, accessed via `get_theme(dark=None)`:
- **Surfaces**: `surface_canvas`, `surface_subtle`, `surface_control`, `surface_control_hover`, `surface_gutter`, `surface_table_alt`, `surface_selected`, `surface_menu`.
- **Text**: `text_primary`, `text_secondary`, `text_muted`, `text_quiet`, `text_disabled`, `text_on_accent`, `text_accent`.
- **Borders & Focus**: `border_subtle`, `border_default`, `border_hover`, `border_selected`, `accent_focus`, `accent_focus_primary`, `splitter_grip`, `splitter_hover`.
- **Actions**: `accent_primary`, `accent_hover`, `accent_progress_track`, `accent_progress_fill`, `danger_bg`, `danger_hover_bg`, `danger_border`, `danger_fg`.
- **Semantic Status**: `status_{good,warn,bad,neutral,error}_{bg,fg}`, `status_info_fg`, `status_caution_fg`.
- **Scope Badges**: `scope_{object,multi,scene}_{bg,fg}`.
- **Data Visualization**: `viz_histogram_bar`, `viz_histogram_brush`, `viz_group_tones`, `viz_cavity_recess`, `viz_cavity_enclosed`.

All primary/secondary text pairs in both themes must satisfy **WCAG 2.1 AA contrast (>= 4.5:1)**; muted/status/border indicators must satisfy **>= 3.0:1**.

---

## 3. Shared UI Chrome & Anti-Pattern Enforcement Matrix

Every one of the 14 UI anti-patterns maps to a concrete engineering mechanism in `pymolplugins/ui/`:

| # | Anti-Pattern | Engineering Rule / Shared Primitive |
|---|---|---|
| 1 | **Flat Hierarchy** | Enforce `role="primary"`, secondary, `role="quiet"`, `role="danger"` in `panel_style.py`; never ship equal-weight button walls. |
| 2 | **Card Proliferation** | Use 3 surface tiers (`canvas` / `elevated` / `sunken`) and clean `1px` dividers; avoid nested boxes inside boxes. |
| 3 | **Excessive Whitespace** | Use 4px grid `SPACING` constants; keep scientific inspection tables and controls dense yet scannable. |
| 4 | **Mystery Meat Navigation** | Pair icons with tooltips, accessible names, and explicit labels (`"SSH login program"`, `"Fields"`, `"Resolution note"`). |
| 5 | **Modal Overuse** | Use `ErrorBanner` for recoverable errors, `show_non_modal_info()` for help popups, and `setModal(False)` for filter/inspector dialogs. |
| 6 | **Navigation Thrashing** | Keep related actions in stable tabs/sections; never jump tabs behind the user's back. |
| 7 | **Mode Error** | Render active editing scope with `ScopeBadge` (`object` / `multi` / `scene`) so single-object vs whole-scene edits cannot be confused. |
| 8 | **False Affordance** | Interactive link buttons (`position_label`) must show `PointingHandCursor`; `QSplitter::handle` must render a visible grip; read-only displays must not look editable. |
| 9 | **Confirmation Fatigue** | Reserve confirmations strictly for irreversible destructive actions; use undo/non-destructive defaults elsewhere. |
| 10 | **Layout Shift** | Use `InlineFeedbackBar` (`retainSizeWhenHidden(True)`) for progress/status/cancel rows and fixed-height `QStackedWidget` for dynamic scope headers. |
| 11 | **Scroll Hijacking** | Call `install_wheel_guard(root)` on every scrollable workspace so unfocused `QComboBox` / `QAbstractSpinBox` / `QSlider` ignore wheel events. |
| 12 | **Focus Stealing** | Call `safe_restore_focus(owner, target, fallback)` after async jobs complete; never call unconditional `.setFocus()` when another window or PyMOL's 3D viewport is active. |
| 13 | **State Loss** | Persist splitter geometry and form state cleanly (`QSettings`), and disable only mutating controls during background work so read-only inspection remains intact. |
| 14 | **Notification Overload** | Consolidate transient status in `InlineFeedbackBar.status` (`StatusLabel.set_transient`) and errors in a single `ErrorBanner`; never stack blocking alerts. |

---

## 4. Phase 8 UX Interaction Principles

Phase 8 elevates visual consistency into end-to-end user-centered interaction engineering across all workspaces. See `docs/ux_evaluation_playbook.md` for the full 6-pillar HCI mapping, 5 structural-biology evaluation tasks, and quantitative usability targets; automated invariants live in `tests/architecture/test_ux_interactions.py`.

1. **Anti-Mode-Error Chips (`pymolplugins/ui/ux_widgets.py::ActiveModeChipBar`)** — Render active filters, triage modes, and non-default constraints as removable semantic chips (`role="modeChip"`) that hide cleanly when empty and clear in one click.
2. **In-Place Navigation (`pymolplugins/ui/ux_widgets.py::InlineJumpBadge`)** — Replace modal "Go to..." dialogs with clickable `current / total` badges that switch in place to an inline-validated jump field (`Enter` commits, `Esc` or `FocusOut` cancels).
3. **Modeless Discoverability (`pymolplugins/ui/ux_widgets.py::ShortcutCheatSheetDialog`, `Ctrl+Shift+P` / `pp_palette`)** — Pair keyboard-first accelerators with a strictly non-modal (`isModal() == False`) `?` shortcut reference and fuzzy Command Palette so users recognize commands without freezing PyMOL's 3D viewport.
4. **Reversible Microinteractions & Determinate Progress (`pymolplugins/ui/panel_style.py::InlineFeedbackBar`)** — Acknowledge quick actions via `show_transient(..., action_text="Undo", on_action=cb)` and report known-length tasks with `set_determinate_progress(value, maximum)` while maintaining **0 px vertical layout shift** across idle, transient, determinate, and indeterminate states.
5. **Non-Blocking Validation & Safe Destructive Gates (`pymolplugins/ui/interactions.py`)** — Mark invalid inputs live via `set_inline_validity(widget, valid, message)` (preserving and restoring the widget's original tooltip), and guard irreversible deletions with `confirm_destructive(...)` using an explicit destructive verb button while keeping `Cancel` as both the default and escape button.

