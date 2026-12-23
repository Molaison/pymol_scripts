# PyMOL Plugins Development Guide

## Project Structure
- Python scripts for PyMOL visualization and analysis
- Mix of standalone scripts and Qt-based plugins
- Primary target: PyMOL 2.x with Qt interface

## Stitch Loop product context

For product or UX decisions, use the `stitch_loop` MCP server. Call
`stitch_find` with `{"resource":"contexts"}`, then `stitch_get` with
`{"resource":"context","id":"<id>"}` for **PymolPlugins · 产品目标与验收标准**.
The Windows CLI equivalent is `scripts\stitch.cmd find contexts` followed by
`scripts\stitch.cmd get context <id> --expand` (Node.js 20+).

The project workspace in `.stitch.json` tracks `Molaison/pymol_scripts`.
Use `CONTEXT.md` and the working tree for local changes and validation evidence.
Keep product context queries scoped to this workspace.

### Stitch Loop and Codex responsibilities

Keep every project Loop at `CREATE_SUGGESTIONS`. Stitch Loop may analyze
the repository, suggest improvements, prioritize and sequence tasks, describe
dependencies and acceptance criteria, and track feedback. Hand implementation
to Codex within the scope authorized by the user. Never ask Stitch to implement
fixes, trigger another repair service, create branches or PRs, commit, push,
deploy or reload the plugin. Codex owns reproduction, code changes, acceptance,
rollback and delivery.

## 术语 guided 优化

For every UI/UX change or review, use [design.md](design.md) to identify
friction in the affected PyMOL workflow. The long-term goal is to reduce
mistakes, lost state, repeated actions and panel switches while keeping the
3D view usable and progress, errors and unsaved changes visible.

1. Start with the user's own words or an observed problem. Walk through the
   affected task, including adjacent steps. Check for friction even when the
   user has not reported a specific UI issue.
2. Use the relevant terms in `design.md`, especially sections 九 and 十.
   Name the control, the action and the consequence. Treat examples from
   other products as prompts for inspection. Mark code-only findings as
   pending reproduction.
3. Propose a concrete change and a measurable acceptance condition. For
   example, if saving a label moves focus out of the review panel, check
   Focus Management by trying the next keyboard action without a mouse click.
   Keep changes within the requested scope.
4. Repeat the same task in Windows PyMOL before and after a change. Report
   the observed difference using steps, focus or selection state, screenshots
   or timing as appropriate. Follow the host validation notes below.

In `stitch_loop`, use `stitch_get` for the **术语 guided 优化** goal
(`{"resource":"loop","id":"72lEMoKzoHM"}`) and the **design.md** context
(`{"resource":"context","id":"a711ab51-a027-43bd-bfc3-6a94cc13f34a"}`).
The loop generates suggestions. Verify each finding against the local version.
When Stitch is unavailable, follow this section using the repository files.
Keep `design.md` as the source of truth. When it changes, update the existing
Stitch context in place and verify the full text, or report a pending sync.

## Build/Test Commands
```bash
# No formal build system - scripts run directly in PyMOL
# Test individual script: `run script_name.py` in PyMOL console
# Test plugin: load via Plugin Manager or `run plugin_name.py`
# Validate syntax: `python -m py_compile script_name.py`
```

## Code Style Guidelines

### Imports
```python
from pymol import cmd          # Core PyMOL API first
from pymol.Qt import QtWidgets # PyMOL Qt components
import standard_library        # Standard lib third
import traceback              # Exception handling
```

### Function Style
- Use `snake_case` for functions and variables
- Docstrings with Args/Returns for public functions
- Keep functions under 50 lines, classes under 200
- Single responsibility per function

### Error Handling
```python
try:
    # PyMOL operations
except Exception as e:
    print(f"Error: {e}")
    traceback.print_exc()  # Always include traceback
```

### PyMOL Integration
- Use `cmd.extend()` to register new commands
- Implement `__init_plugin__()` for menu integration
- Store plugin state in global variables if needed
- Use `cmd.get_setting_text()` to preserve user settings

### File Organization
- One plugin per file
- Keep related visualization scripts in `visualization/`
- Command-line tools as standalone scripts in root

## Fix delivery, hot reload and rollback

1. For every plugin change, bump `__version__` in `pymolplugins/__init__.py`
   to a higher, unpublished version before validation. Include the version
   bump in the same commit as the plugin change.
   Verify each fix in Windows PyMOL on a hidden desktop. Commit the verified
   change promptly, one feature per commit. Include only related files.
2. Immediately make the fix available in the daily PyMOL installation. Keep
   the complete working installation as a fallback. Stage the candidate in
   the sibling directory `.pymol_plugins-previous`, archiving any existing
   fallback under a unique name first. Preserve local settings and other plugins.
   Keep the one-click toolbar control available in both builds, even after
   restart. The fallback carries the `.pymolplugins-rollback` marker. When
   staging a new build, mark the outgoing build and clear the marker from the
   candidate before switching.
3. In an idle PyMOL session, use the toolbar's **Roll back** or **Restore latest**
   action to swap installations and call `pp_reload` in one click. Verify the
   button changes direction. Keep `scripts/windows/switch_plugin.py` for recovery.
   For other open sessions using the same installation, call `pp_reload` only.
   Preserve the scene, selection, drafts and active jobs. Wait for busy operations
   to finish. Obtain consent before GUI automation on the active desktop.
   If PyMOL is closed, use its bundled `python.exe -I scripts/windows/switch_plugin.py`
   from the repository, then verify the installed build on a hidden desktop.
4. Check the affected action in an already-open panel after reload and in a
   newly opened panel. Exercise switching back and forward. If the fix breaks
   the workflow, restore the working version immediately and report the failure.
   Record the installed path, fallback and observed behavior.
5. Integrate verified commits into local `main`, promptly push them to GitHub
   and verify the remote branch tip. Respect explicit local-only requests.
   Keep unrelated unpublished commits out of the push. Never force-push.
6. After each push to `main`, follow **Build and publish plugin**
   (`.github/workflows/package.yml`) for the pushed commit until it finishes.
   Confirm the ZIP build and artifact upload succeeded.
7. For every plugin update, verify that GitHub's latest published release is
   `v<version>`, its tag resolves to the pushed commit, and its installable
   `PymolPlugins-<version>.zip` downloads successfully. The workflow can
   succeed while skipping publication when the release already exists.
   Fix failures and verify again before declaring delivery complete. Preserve
   published assets and use a new version for any replacement. Report the
   version, workflow run and direct ZIP link, or the exact blocker.

## Windows Host Validation Notes
- Maximized-window checks must compare primary actions with the actual Windows
  taskbar rectangle. With auto-hide enabled, both native `rcWork` and Qt
  `availableGeometry()` can include a visible taskbar; `visibleRegion()` alone
  misses this overlap. Also expand/collapse annotation fields without resizing
  the host to exercise scroll-area size-hint updates.
- Batch processing must use unique temporary names per pair. In Windows PyMOL
  3.1.3.1 GUI tests, recycling deleted names eventually left molecule objects
  present but their named selections invalid. Cover long sequences, not just
  one pair; keep fixed references read-only and copy them into each pair.
- A Host process exit code is not sufficient evidence. Persist final JSON
  before `cmd.quit()`; closing `PyMOLQtGUI` early can exit before assertions or
  tracebacks are recorded. Verify output coordinates and source hashes.
- Standalone Qt harnesses must retain the QApplication Python object until
  final JSON is written. Its destruction when a helper returns can terminate
  Windows PyMOL with code 9 after assertions but before the result is recorded.
- In Qt GUI tests, click the menu-arrow subcontrol of `MenuButtonPopup` tools;
  their main button executes a different action. Start undo-state checks from
  an explicitly enabled test baseline instead of the unfinished startup state.
- Styled Qt layout checks must inspect table header/data viewports separately:
  opaque child painting is excluded from the parent's `visibleRegion`. Scroll
  padded inputs with `ensureVisible` and their full mapped bounds;
  `ensureWidgetVisible` can expose only the input cursor. Wait for modal window
  activation and the actual completion popup before sending acceptance keys.
- Qt stylesheet minimum sizes can override `setFixedSize` during polishing.
  Keep icon-role min/max dimensions explicit in the shared stylesheet and test
  both standalone and annotation-menu entry paths.
- Workspace content is a QWidget inside a native QDockWidget. Qt acceptance
  must register its real main-window fixture with `pymol.gui.get_qtwindow()`,
  isolate `PYMOLPLUGINS_UI_SETTINGS`, resize the floating host, and compare
  activation to `content.window()`. Never use activeWindow as the desktop owner.
- Check mode switches during real asynchronous saves/preparation/runs. Native
  float controls are visible on embedded docks; a floating Windows title bar
  uses OS controls instead. Test both menu/native transitions, vetoed close,
  reopen position/width, and restoration of only the plugin-owned constraints.
- In the standalone Windows Qt harness, QTest waits alone may leave a stale
  OpenGL framebuffer even without plugin docks. Explicitly repaint before
  pixel comparisons, and use native screen capture for full-window images;
  QWidget.grab may omit a QGLWidget surface. Do not label this as proof of
  unattended redraw timing or silently replace a failed renderer assertion.
- QLineEdit's native completer can insert the highlighted first history item
  before acceptance. Source-path history must own insertion through activation
  and explicit Tab/Enter; test paste followed immediately by an import click.
- Completion acceptance must handle key events on both the input and the
  popup. QCompleter can hide the popup then forward Enter to `returnPressed`,
  prematurely submitting a filter. Test actual popup Return/keypad Enter,
  then submission with the popup closed; input-only Tab tests miss this case.
- Directory scans and legacy inline annotation reads belong in import workers.
  CSV state-path identity also scans the parent directory: prepare/cache that
  path before Qt commit, and never calculate it when queuing a background save.
  Reuse prepared structure paths without probing remote files again on commit.
- Source import acceptance is `tests/host/annotator_source_review_smoke.py`.
  Wait for both asynchronous headers and the dependent import. Record injected
  slow-I/O responsiveness separately from real remote-source timing.
- SSH acceptance must include a default-config URI on the bundled Windows
  Python, the configured login program, and the real source. Explicit `-F`
  fixtures miss Python 3.10's empty-query parsing failure. Keep one authenticated
  read connection so per-operation OTP leases do not stall an import; never
  reset or bypass the login program's code-allocation policy.
