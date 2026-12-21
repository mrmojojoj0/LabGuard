# Software UI — improved copies

Styling/UX-only pass over the 8 software-management files. Exports, props,
hooks/queries/mutations, API calls, query keys, polling intervals, role
gating, form fields/validation, install/uninstall/deploy/cancel flows, toast
messages, and disabled conditions are preserved (verified by grep comparison
of exports, API method names, query keys, invalidations, and refetch
intervals against the originals; all 8 files parse with esbuild TSX loader).
Full typecheck still needs the project (`./api`, `../../components/ui`,
`../../lib/types`, auth/toast providers).

Common: icon chips, status badges with dots (pulsing while active),
relative times with absolute time in `title`, sticky table headers, row
hover, focus-visible rings, motion-safe animation only, no new dependencies,
no `autoFocus`/`title` passed to shared `Button`, scroll areas use wrapper
padding + inner scroll with `p-1`/`scroll-px-1` ring clearance. Mojibake
(`â€"`) in SoftwarePage/DeviceSoftware fixed to proper `—` / `…`.

## Per file

- **SoftwarePage.tsx** — stat cards with icon chips, warning tint when
  stale/never counts > 0; most-common chips with hover/selected ring;
  labeled filters with focus rings + clear-filters button with active count;
  sticky-header table with app icon chips and source/count badges;
  pagination range text + chevrons; installations drawer with backdrop blur,
  Escape-to-close, selection summary, bulk progress bar with %; installation
  cards with version/source/scope chips; bulk-uninstall dialog upgraded
  (blur, Escape, Cancel focused, danger chip).
- **DeviceSoftware.tsx** — offline icon empty state; collection status/freshness
  dot badges, relative collection times; partial errors as warning alert;
  bulk progress bar; sticky table with selected-row highlight and
  scope/source badges; button hierarchy with count badge; bulk dialog upgraded.
- **DeviceSoftwareInstaller.tsx** — labeled WinGet search; results as
  selectable cards with metadata chips; GUI installer drop-zone card;
  uploaded installers as cards with relative times + local name filter;
  recent jobs with status badges and active progress bars; confirm dialog
  with selected-item summary, scope help text, Escape, Cancel focus.
- **InventoryUninstallAction.tsx** — unsupported/role states as muted badges;
  submitted-job status badge; danger-tinted uninstall button; confirm dialog
  with item-details card, method radio cards, warning callout, Escape,
  Cancel focus, pending spinner. Safety helpers verbatim.
- **SoftwareCatalogAdmin.tsx** — WinGet availability pill, source chips,
  discover rows with per-row Adding spinner; add-package form with labels/help
  and scope toggle chips; catalog entries as cards with approval badges,
  header counts, search + manager filter, per-card pending spinners.
- **SoftwareDeploymentPage.tsx** — search results with metadata chips; jobs
  table with status badges, progress bars, relative times, summary chips;
  clear-finished-jobs `window.confirm` → in-app dialog; install dialog with
  target summary (count/scope/device chips, zero-target warning), select
  all/clear, lab eligibility bar, Escape.
- **SoftwareJobCancelButton.tsx** — danger-tinted trigger; `window.confirm`
  → z-[130] in-app dialog preserving the exact confirm sentence, "Keep job"
  focused, Escape/backdrop dismiss (blocked while pending), focus returns
  to trigger.
- **SoftwareManagementControls.tsx** — grouped panels with icon chips;
  catalog search + manager filter toolbar with clear button; WinGet discovery
  card with per-row Adding spinner; jobs table with action/status badges,
  progress bars, relative start times; clear-finished-jobs `window.confirm`
  → in-app dialog; install dialog upgraded (blur, Escape, Cancel focus).

## Behavior changes (only these)

1. Three `window.confirm` flows (cancel job; clear finished jobs ×2) are now
   in-app dialogs with the same warning copy; on mutation error the dialog
   stays open for retry, on success it closes. Escape/backdrop dismissal is
   blocked while pending.
2. Existing dialogs/drawer gained Escape-to-close and Cancel autofocus.
3. New client-side helpers only: clear-filters, clear-search buttons,
   uploaded-installer name filter, device select-all/clear in deployment
   install dialog. No API changes.
4. Display-only: relative times, progress bars, badges, count chips,
   per-row pending labels via mutation `variables`.

## Assumptions

- Field shapes are exactly as used in the originals (e.g. job
  `status/progress_percent/progress_message/started_at`, catalog
  approval/manager/policy fields).
- CSS variables `--color-surface`, `--color-primary-soft`, success/warning/
  danger soft variants exist (used elsewhere in the UI).
- `mutation.variables` typing (e.g. `importDiscovered.variables`) should be
  confirmed by a project `tsc` pass; esbuild verifies syntax only.
