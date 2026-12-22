# Deprecated local GUI capture preview

The local `gui_components.json` capture viewer has been retired from the active dashboard. Its Vite endpoint for serving or bundling the root capture file has been removed.

The server-backed GUI interaction inbox and shared cache manager remain active
under `labguard-dashboard/src/features/gui-preview`. GUI capture output can
still be produced by the repository's `gui_tester.py` diagnostic tool.
