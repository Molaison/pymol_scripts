# PymolPlugins Core Architecture Constitution

This document defines the foundational layering, scene object model, and
cross-feature interaction laws for `pymolplugins`. Its purpose is to eliminate
`feature × feature` special-case proliferation (such as ad-hoc `View × Reference`,
`Align × Derived`, and `Color × Overlay` branches) by replacing imperative,
cross-coupled mutations with orthogonal primitives.

---

## 1. Strict Three-Layer DAG

Dependencies flow strictly downward. Upper layers compose lower layers; lower
layers **never** import upper layers or Qt UI widgets.

```text
Layer 2: Workspaces & UI (workflow orchestration, Qt panels, menu dispatch)
  annotation/   collections/   targets/   rfd4/   host/   tasks/
      │
      ▼
Shared Qt UI Foundation (reusable Qt primitives; never imports Layer 2)
  ui/
      │
      ▼
Layer 1: Orthogonal Domain Engines (UI-agnostic capabilities)
  alignment/    presentation/  dataset/   interactions/   geometry/
  styles/       residues/      follow/    grouping/       navigation/
  remote/       worker/
      │
      ▼
Layer 0: Kernel (pure Python, zero Qt)
  scene/        core/
```

### Hard Rules
1. `pymolplugins/scene/` may only import the Python standard library and
   `pymolplugins.core`. Never Qt, never Layer 1, never Layer 2.
2. `pymolplugins/core/` may not add new dependencies on Layer 1 or Layer 2.
3. Layer 1 engines (`alignment/`, `presentation/`, `dataset/`, `geometry/`,
   `interactions/`, etc.) must remain UI-agnostic and must not import Layer 2
   workspaces (`annotation/`, `collections/`, `targets/`, `rfd4/`, `host/`).
4. Shared tools in `host/` (e.g., `compare_structures`, `show_presets`,
   `focus_*`) must compose Layer 0/1 engines, not `annotation/` internals.
5. All existing legacy violations are frozen in a **shrinking ratchet** inside
   `tests/architecture/test_layer_boundaries.py`. Adding any new cross-layer
   import fails the architecture test suite immediately.

---

## 2. Scene Object Roles (`pymolplugins/scene/roles.py`)

PyMOL exposes only flat object names. Every object managed by `pymolplugins`
must be registered in `SceneRegistry` with an explicit `SceneRole` and owner:

| Role | Meaning | Default Camera Policy | Lifecycle & Mutation Rules |
| --- | --- | --- | --- |
| `PRIMARY` | Active inspected/candidate structure | `ALLOW` | Full view & overlay participation |
| `REFERENCE` | Context structure (fixed session ref or CSV row ref) | `NEVER` | Governed by `ReferenceViewPolicy`; never hijacks camera |
| `OVERLAY` | Temporary comparison/superposition object | `NEVER` | Scoped to comparison session; cleaned up on exit |
| `DERIVED` | Generated geometry owned by a parent object (cavity, membrane, PLIP dashes, CDR markers, axes) | `NEVER` | Must declare `parent`; hide/transform/delete cascades automatically from parent |
| `EXTERNAL` | User-loaded unmanaged PyMOL object | `NEVER` | Protected from destructive operations (`delete` raises `ExternalObjectError`) |

---

## 3. Four-Stage Deterministic Pipeline (`pymolplugins/scene/pipeline.py`)

Every visual or spatial mutation belongs to exactly one stage:

```text
Stage 0: POSE        — Rigid transforms & alignment (coordinates only; cascades to DERIVED)
Stage 1: BASE_VIEW   — Mutual-exclusive base representation (at most one per object)
Stage 2: OVERLAY     — Composable semantic overlays (CDRs, PLIP, mutations, pocket markers)
Stage 3: FINISH      — Style presets, fixed color overrides, Role context finish, Camera policy
```

### The Five Constitutional Laws
1. **Spatial vs Visual Separation**: Stage 0 (`POSE`) never changes colors or
   representations. Stages 1–3 (`BASE_VIEW`, `OVERLAY`, `FINISH`) never alter
   atomic coordinates.
2. **Role-Driven Policy, Zero Feature Branching**: Views operate on an object
   and declare capabilities via `ViewSpec` (`supports_reference`,
   `preserve_heteroatom_colors`, `allows_camera_focus`). Whether a `REFERENCE`
   follows the `PRIMARY` view is resolved purely by `effective_base_view()`
   from `ReferenceViewPolicy` (`INHERIT_PRIMARY` / `KEEP_OWN` / `HIDDEN`) and
   `ViewSpec.supports_reference` — never by `if view == "interface"` scattered
   across reference modules.
3. **Derived Ownership & Cascading Lifecycle**: Every generated artifact
   registers with `role=SceneRole.DERIVED` and `parent=<owner_object>`.
   Enabling, disabling, transforming, or deleting the parent cascades
   automatically through `SceneRegistry`.
4. **Single Active Base View + Composable Overlays**: Each managed object has
   at most one active `BaseView`. Switching views cleanly replaces Stage 1 and
   re-evaluates Stage 2 overlays and Stage 3 finish deterministically.
5. **Non-Destructive External Objects & Camera Safety**: `EXTERNAL` objects are
   never silently deleted or overwritten. Any operation under
   `CameraPolicy.NEVER` runs inside `CameraGuard`, guaranteeing camera
   invariance even on error.

---

## 4. Incremental Migration Roadmap

- **Phase 1 (Implemented)**: Architecture constitution, `pymolplugins/scene/`
  kernel (`SceneRole`, `SceneRegistry`, 4-stage pipeline contracts,
  `CameraGuard`), and AST dependency-direction ratchet tests.
- **Phase 2 (Implemented)**: Introduced `pymolplugins/presentation/`
  (`SceneReconciler` + `ViewRegistry` + `OverlayRegistry`), migrated
  `review_view_presets`, `bundle_view`, `view_colors`, `antibody_cdrs`,
  `reference_track` appearance, and `host/show_presets` onto the 4-stage
  pipeline.
- **Phase 3 (Implemented)**: Consolidated `comparison.py`, `reference_track`
  alignment, `pocket_compare`, `host/compare_structures`, and `collections`
  pose logic into `pymolplugins/alignment/` (`AlignmentSpec` /
  `AlignmentResult` / `RigidTransform` / `Kabsch`).
- **Phase 4 (Implemented)**: Extracted `pymolplugins/dataset/` (unified
  `Record`/`RecordSet`, `ClusterPartition`, standalone `clustering.py`,
  filtering/profiles, path resolution/caching/materialization, file annotation
  I/O, view sorting/export, and unified representative + joint-quantile
  sampling shared by `annotation`, `targets`, `remote`, and `collections`),
  extracted pure `presentation/command_templates.py`, and shrank the cross-layer
  ratchet to 28 edges.
- **Phase 5 (Implemented)**: Eliminated all upward layer leaks (`L0 -> upper`
  = 0, `L1 -> L2` = 0) via `core/exec_checked.py`, `core/ui_actions.py`,
  completion registrar inversion in `core/parameters.py`, and
  `remote/ai_provider.py`; extracted `scene/signatures.py`,
  `presentation/bundle_view.py`, and the shared Qt foundation `pymolplugins/ui/`
  (`panel_style`, `icons`, `view_controls`, `view_jobs`, `compare_scene`,
  `collapsible`); eliminated the 4-package `("host", "rfd4", "targets", "tasks")`
  cycle and shrank the cross-layer ratchet from 28 to 3 edges.
- **Phase 6 (Implemented)**: Established the unified Qt UI Design System
  (`docs/ui_design_guidelines.md`), pure-Python Primitive & Semantic design
  tokens (`ui/tokens.py`), token-rendered QSS and shared chrome components
  (`ui/panel_style.py`: `InlineFeedbackBar`, `ScopeBadge`, `ErrorBanner`,
  `StatusLabel`, `ElidedLabel`), anti-pattern interaction guards
  (`ui/interactions.py`: `install_wheel_guard`, `safe_restore_focus`,
  non-modal info dialog lifecycle), and architecture guard suite
  (`tests/architecture/test_ui_design_system.py`).
- **Phase 7 (Implemented)**: Closed the final 2 Layer-1 package cycles to reach
  **0 package cycles across all 21 subpackages** (`LEGACY_CLEAN_PACKAGE_CYCLES =
  frozenset()`):
  - Moved `AppearancePage` from `styles/widgets.py` to `ui/appearance_page.py`,
    breaking the `("residues", "styles")` cycle and making `styles/` 100%
    Qt-free (`STRICT_NO_QT_PACKAGES`).
  - Inverted `remote -> interactions` via Layer-0 `core/remote_hooks.py`
    (`RemoteStaleResultError` + PLIP commit handler hook wired by
    `pymolplugins.__init__._install_default_hooks()`), and moved canonical
    `interface_atoms.py` from `presentation/` to `interactions/` (with an
    identity-preserving shim in `presentation/interface_atoms.py`), breaking the
    `("interactions", "presentation", "remote")` cycle into a strict DAG
    (`core -> remote -> interactions -> presentation`).
  - Extracted pure-Python `annotation/state.py` (`AnnotatorState`,
    `ensure_state_fields`, immutable load/staging records, persisted-config
    validators, and completion token helpers) from `annotation/plugin.py` with
    zero PyMOL/Qt imports and hot-reload identity preservation.
