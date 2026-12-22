# Archived client GUI automation and storage scanner

This code was moved out of the client package to the repository-root
`deprecated/client/` archive. It is not imported or packaged by the active
client. WinGet is the active package-manager workflow, and active storage scans
use `labguard-client/src/labguard_client/features/storage/optimized.py`.

The former `labguard_client.gui_automation` import shim is archived alongside
the worker; active client code must not import or launch these modules.
