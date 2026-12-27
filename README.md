# LabGuard

LabGuard is a Windows lab device management system. The current implementation is through v0.6 individual software management; v0.7 bulk deployment is planned but not implemented.

For a fresh coding-agent handoff, start with [Development State](docs/LabGuard_Development_State.md), then [Architecture](docs/LabGuard_Architecture.md). See [LAN deployment](docs/LabGuard_LAN_Deployment.md) for setup and project READMEs under `labguard-server`, `labguard-client`, and `labguard-dashboard` for their commands.

## Repository layout

- `labguard-client/` — Windows endpoint agent and its tests.
- `labguard-server/` — backend API, database migrations, and tests.
- `labguard-dashboard/` — web dashboard and frontend tests.
- `docs/` — architecture, deployment, and feature design guides.
- `docs/reports/` — system and feature audit reports.
- `python-rdp/` — standalone RDP support project.
- `deprecated/` — archived implementations that are not part of the current projects.
- `labguard-client/tools/` — GUI capture and software diagnostics for the client.
- `labguard-client/tests/` — client unit tests, including GUI extractor checks.
- `scripts/` — Windows launchers, the client build/restart helper, and the wheel installer TUI.
