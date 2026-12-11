# LabGuard Dashboard Agent Instructions

This is an independent React/Vite administrative dashboard. Treat the existing server API as the contract; do not simulate missing backend capabilities or invent API routes/events. Changes to server/client are outside this project's scope unless the user explicitly authorizes a cross-project task.

- Keep all HTTP calls in `src/features/*/api.ts` or `src/lib/api.ts`.
- Admin sessions are HttpOnly cookies. Always use `credentials: "include"`; send the in-memory/session-tab CSRF token in `X-CSRF-Token` for mutations.
- Never store administrator passwords or session cookies/secrets in browser storage. Do not expose device private keys or password hashes.
- Honor server roles for controls, but rely on server RBAC as authority.
- The agent WebSocket accepts only device ticket credentials and agent events. Never connect the dashboard to it.
- Mark unsupported data/actions as unavailable or coming soon. No fake responses.
- Remote terminal is a separately authorized cross-project milestone, gated on a physical enablement control implemented and enforced by the server. When its API exists, expose it only to SUPER_ADMIN, require the operator's reason and explicit high-risk confirmation, show the target, physical-gate state, execution identity, and session expiry, and provide a prominent close control. Use same-origin REST calls through feature API modules with CSRF on mutations; never connect a browser to the agent WebSocket. Disable session start when gate status is false, stale, or unknown.
- The separately authorized Exam Management foundation uses existing room assignments, server schedules, heartbeat state, WFP/peripheral history and screenshot APIs. Clearly label desired policies as unenforced until the client confirms an applied policy version; never present a saved exam policy as proof that a restriction is active.
- v0.6 individual software management is implemented at `/deployment` and in device Software tabs. Keep catalog approval Super Admin-only, job creation LAB_ADMIN+, and rely on server-side RBAC/CSRF. Show persisted job state only; do not fabricate progress/results.
- A future bulk deployment page must reuse existing catalog and job APIs/infrastructure after the v0.7 contract exists. Do not add bulk deployment, arbitrary execution outside the dedicated remote-terminal sessions, process termination, or USB blocking during a v0.6 maintenance task.
