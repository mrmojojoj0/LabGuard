# Deprecated client GUI automation

The GUI installer and uninstaller worker has been moved here and is not used by
the active client agent. The agent rejects legacy `GUI` software jobs before
starting a package manager. WinGet is the only active package-manager workflow.
The previous storage scanner is also archived here; all active storage scans use
the optimized scanner. The deprecated package is excluded from client builds.

`gui_automation.py` at the former package path remains as an import-only
compatibility layer for existing source-tree tests. It no longer launches the
worker as a module. New client code must not import or launch this archive.
