# LabGuard v0.7 GUI Software Management Design

## Scope

This milestone extends the current authenticated software-job path. It does not
run installer code on the server, create a second job queue, or send model
credentials to endpoints. It supports individually persisted per-device jobs;
room selection expands to device UUIDs and creates the existing job type for
each device within one authorized request.

## Package approval and installer source

An uploaded file is not executable authorization by itself. A Super Admin must
create/review a GUI installer catalog entry that references an existing,
unexpired upload. The existing catalog approval status gates installation.
Approved WinGet and Chocolatey packages keep their current execution path.
GUI packages use a distinct typed manager and the existing `SoftwareJob`
records, audit, dispatch, and event lifecycle. An install job links the
approved catalog entry and source upload. Before a device can run the job, the
existing authenticated file-delivery mechanism must confirm that the exact
source file is present on that device.

Uninstall is a separate job action. The endpoint rescans the installed
application registry and requires a unique match on normalized display name,
publisher, version, architecture/view, and installation scope. MSI products
are launched through `msiexec /x {product-code}`. EXE uninstaller paths and
arguments are parsed from the registry, validated, and launched without quiet
flags. Ambiguous matches, unsupported command forms, missing executables, and
unexpected dialogs stop for manual intervention.

## GUI execution boundary

GUI automation runs only on the endpoint in the active console user's session.
The LocalSystem service remains the authenticated protocol owner and brokers
bounded GUI observations/actions over its existing WebSocket. It never runs
pywinauto in Session 0 and never sends LLM credentials to the endpoint. The
endpoint validates that an action names a currently observed control and that
the control's type, label, enabled state, workflow, and observation fingerprint
still match. It observes again after each action.

Only allowlisted navigation actions are eligible for automatic execution.
License consent, UAC/security prompts, data removal, generic Yes/OK, Restart,
Cancel, Back, Repair, and controls with ambiguous purpose require manual
intervention. LLM output cannot expand this action allowlist. A successful click
is not job success; the agent verifies process exit and fresh software
inventory, then reports the existing terminal job event.

## LLM and knowledge

The server supports one configured OpenAI-compatible chat-completions endpoint
at a time. `LLM_BASE_URL`, `LLM_MODEL`, and optional `LLM_API_KEY` select either
a local endpoint or a remote HTTPS endpoint. Local HTTP is restricted to
loopback. Calls have a short timeout and bounded request/response sizes. When
unconfigured or unavailable, the workflow stops for administrator/manual
input; it never guesses.

Normalized natural-language commands are exact-match cached with their
structured operation, package identity, target selector, and scope. Every use
revalidates current RBAC, catalog approval, room membership, and device state.
Temporary command requests expire after 24 hours and are stored separately
from reusable command knowledge.

GUI action knowledge is keyed by a fingerprint of operation, approved product,
installer/uninstaller identity, visible page text, prior action, and bounded
control descriptors. Knowledge entries are reusable only when the current
observation matches and the selected action passes endpoint validation. Human
consent/manual-intervention actions are never cached as automatic actions.
Failed or stale actions are invalidated; completion requires independent
inventory verification.

## Database and API

New Alembic models store reusable command knowledge, temporary command requests,
and GUI action knowledge. GUI installer metadata is added to the existing
approved software catalog; GUI jobs remain `SoftwareJob` rows. Server API
routes provide command preview/confirmation, room/device target expansion, and
catalog GUI metadata. Device observations use typed, bounded events in the
existing authenticated WSS session and return only validated action choices.

## Delivery phases

1. Add typed schemas, provider configuration, LLM validation, knowledge models,
   and migrations.
2. Add GUI catalog approval and persisted per-device job creation with
   transactional audit.
3. Add endpoint file staging, active-console worker, safe installer/uninstaller
   discovery, bounded observation/action loop, and verification.
4. Add dashboard catalog and command/deployment controls, progress, and
   manual-intervention status.
5. Add unit/integration tests for command cache, GUI fingerprint matching,
   registry parsing, unsafe actions, job delivery, failure, expiry, and
   PostgreSQL migration compatibility.

No automated test may execute a real installer, uninstaller, or GUI click.
Actual Windows user-session behavior requires a controlled disposable endpoint
and manual verification.
