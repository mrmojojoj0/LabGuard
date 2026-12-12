# Screenshots and Evidence

## Purpose and constraints

Screenshot capture is an on-demand, read-only evidence feature. The Windows service runs in Session 0 and cannot capture the interactive desktop directly, so an authorized capture uses a narrowly scoped helper in the active console session. The helper captures pixels only: it must not show UI, automate input, or perform unrelated user-session work.

## Manual capture pipeline

1. A LAB_ADMIN submits a CSRF-protected capture request for an eligible online device.
2. The server creates durable capture metadata with request expiry and sends a typed capture request over the authenticated device socket.
3. The client validates request ID/expiry and starts the authorized active-console screenshot helper. If there is no active compatible console session, capture fails explicitly.
4. The helper returns an image payload to the service. The client sends the result over the same authenticated channel.
5. Server validates request/device association and size/type bounds, stores metadata and image bytes through the screenshot service, and reports the persisted capture to the dashboard.
6. Capture records expire under the configured 24-hour retention; authorized manual deletion removes evidence and metadata.

## Live screen preview

LAB_ADMIN+ can explicitly start and stop a live-only view from a device's Monitor screen tab and select 720p or 1080p plus JPEG quality 20–80 (default 40). The client targets up to 24 JPEG frames per second; frames exceeding 512 KiB fall back to 960x540 and 10 quality points below the selected setting. The delivered rate varies with the active desktop and network. Capture requires an active console session, is read-only, and does not include audio or input.

Frames are sent over the authenticated agent WebSocket and relayed to the administrator through an authenticated HTTP multipart stream. The server keeps at most the newest frame in memory and does not persist stream frames. Start and stop are audited. There is no fixed time limit; stopping the preview, leaving the page, viewer disconnect, or a stalled stream ends it. The server limits previews to one per device and four concurrent streams. This preview is distinct from screenshot evidence and cannot be reviewed or recovered later.

## Exam burst pipeline

When an exam violation is detected and screenshot-on-violation is enabled, the server queues four capture records: immediately and at +10, +20 and +30 seconds. A server-side dispatcher sends due requests to connected agents. Missing schedules and disconnected endpoints are marked failed. Screenshot failure does not roll back the violation record; they are separate evidence outcomes.

## Storage, privacy and limitations

Screenshots can consume material storage, especially where a violation creates four captures. Expiration and manual deletion are explicit lifecycle controls. Offline agents cannot be captured retroactively after a due request expires. The helper relies on an active console session and Windows deployment behavior; service/session behavior must be verified on the target OS. A screenshot is evidence of a screen at a moment, not proof of policy compliance or user identity. The live preview is not recorded evidence, and 24 FPS is a target rather than a guarantee.

## Source map

Server records, expiry, listing and deletion are in `features/screenshots/service.py`; live frame relay and authenticated streaming routes are in `features/screenshots/streaming.py` and `features/screenshots/stream_api.py`. On-demand endpoint request handling and stream control are in `agent.py`; screenshot and persistent stream capture workers are in `features/screenshots/helper.py`. Screenshot metadata and exam burst migrations are under `labguard-server/migrations/versions`.
