from __future__ import annotations

import asyncio
import json
import logging
import threading
from uuid import UUID, uuid4

from labguard_client.features.remote_desktop.capture import (
    encode_screen_stream_packet,
    start_screen_stream_capture,
)
from labguard_client.features.remote_desktop.input import validate_remote_input

logger = logging.getLogger("labguard_client")


async def run_remote_desktop_loop(
    requests: asyncio.Queue,
    ws,
    pending: dict,
    send_lock: asyncio.Lock,
    stop: asyncio.Event,
    send_session_event,
) -> None:
    async def run_remote_desktop(
        payload: dict,
        input_queue: asyncio.Queue[list[dict]],
    ):
        session_id = UUID(payload["session_id"])
        capture = None
        track = None
        peer_connection = None
        desktop_state_task = None
        mjpeg_task = None
        input_task = None
        capture_start_cancelled = threading.Event()
        capture_task = asyncio.create_task(
            asyncio.to_thread(
                start_screen_stream_capture,
                payload["width"],
                payload["height"],
                payload["quality"],
                interactive=True,
                cancel_event=capture_start_cancelled,
            ),
        )
        try:
            try:
                capture = await asyncio.shield(capture_task)
            except asyncio.CancelledError:
                capture_start_cancelled.set()
                try:
                    capture = await capture_task
                except Exception as capture_error:
                    logging.getLogger("labguard_client.remote_desktop").info(
                        "Remote Desktop startup canceled during endpoint approval (%s)",
                        type(capture_error).__name__,
                    )
                raise
            except Exception as capture_error:
                failure_code = str(capture_error)
                logging.getLogger("labguard_client.remote_desktop").warning(
                    "Remote Desktop startup failed (%s)",
                    failure_code,
                )
                reportable_failure_codes = {
                    "no_active_session",
                    "windows_capture_dependencies_missing",
                    "required_windows_privilege_missing",
                    "desktop_access_denied",
                    "windows_capture_setup_failed",
                    "remote_desktop_uac_cancelled",
                    "remote_desktop_elevation_timeout",
                    "remote_desktop_interactive_user_unavailable",
                    "remote_desktop_interactive_session_privilege_missing",
                    "remote_desktop_elevation_dependencies_missing",
                    "remote_desktop_elevation_broker_start_failed",
                    "remote_desktop_elevation_failed",
                    "remote_desktop_elevation_required",
                    "remote_desktop_start_cancelled",
                    "remote_desktop_elevation_authentication_failed",
                    "remote_desktop_elevation_handshake_invalid",
                    "remote_desktop_elevation_broker_failed",
                }
                if failure_code not in reportable_failure_codes:
                    if failure_code.startswith(
                        "remote_desktop_elevation_failed_windows_",
                    ):
                        pass
                    else:
                        failure_code = "remote_desktop_start_failed"
                try:
                    acknowledgement = await send_session_event(
                        ws,
                        "client.remote_desktop.start.failed",
                        {
                            "session_id": str(session_id),
                            "code": failure_code,
                        },
                        pending,
                        send_lock,
                        timeout=10,
                    )
                    if not acknowledgement.get("accepted"):
                        logging.getLogger(
                            "labguard_client.remote_desktop",
                        ).warning(
                            "Server rejected Remote Desktop startup failure "
                            "report (%s)",
                            acknowledgement.get("reason", "unknown"),
                        )
                except Exception as report_error:
                    logging.getLogger(
                        "labguard_client.remote_desktop",
                    ).warning(
                        "Could not report Remote Desktop startup failure (%s)",
                        type(report_error).__name__,
                    )
                raise
            video_transport = payload.get("video_transport", "webrtc")
            if video_transport not in {"webrtc", "mjpeg"}:
                raise ValueError("remote_desktop_video_transport_invalid")
            input_channel = None
            connected = asyncio.Event()
            connection_failed = asyncio.Event()
            if video_transport == "webrtc":
                from aiortc import (
                    RTCConfiguration,
                    RTCPeerConnection,
                    RTCSessionDescription,
                    RTCRtpSender,
                )
                from labguard_client.features.remote_desktop.webrtc import (
                    ScreenCaptureVideoTrack,
                    configure_h264_sender_bitrate,
                )
                from labguard_client.features.remote_desktop.ice import (
                    to_aiortc_ice_servers,
                )

                peer_connection = RTCPeerConnection(
                    RTCConfiguration(
                        iceServers=to_aiortc_ice_servers(
                            payload.get("ice_servers"),
                        ),
                    ),
                )
                track = ScreenCaptureVideoTrack(
                    capture,
                    fps=payload["target_fps"],
                )
                sender = peer_connection.addTrack(track)
                configure_h264_sender_bitrate(sender)
                input_channel = peer_connection.createDataChannel(
                    "labguard-input",
                    ordered=True,
                )
                h264_codecs = [
                    codec
                    for codec in RTCRtpSender.getCapabilities("video").codecs
                    if codec.mimeType.lower() == "video/h264"
                ]
                if not h264_codecs:
                    raise RuntimeError("h264_encoder_unavailable")
                for transceiver in peer_connection.getTransceivers():
                    if transceiver.sender is sender:
                        transceiver.setCodecPreferences(h264_codecs)

                @input_channel.on("message")
                def on_remote_input(message):
                    try:
                        if isinstance(message, bytes):
                            message = message.decode("utf-8")
                        if not isinstance(message, str) or len(message.encode("utf-8")) > 48 * 1024:
                            raise ValueError("remote_input_invalid")
                        event = validate_remote_input(json.loads(message))
                        capture.send_input_event(event)
                        response = {
                            "kind": "ack",
                            "event_id": event["event_id"],
                            "accepted": True,
                        }
                    except (UnicodeDecodeError, ValueError, RuntimeError, OSError) as exc:
                        logging.getLogger("labguard_client.remote_desktop").warning(
                            "Remote input was rejected (%s)",
                            str(exc)[:96],
                        )
                        event_id = None
                        try:
                            decoded = json.loads(message) if isinstance(message, str) else {}
                            event_id = decoded.get("event_id") if isinstance(decoded, dict) else None
                            UUID(event_id)
                        except (TypeError, ValueError):
                            return
                        response = {
                            "kind": "ack",
                            "event_id": event_id,
                            "accepted": False,
                            "code": str(exc)[:64],
                        }
                    if input_channel.readyState == "open":
                        input_channel.send(json.dumps(response, separators=(",", ":")))

            async def send_desktop_state():
                nonlocal capture
                last_cursor_state = None
                last_input_desktop_state = None
                helper_restarts = 0
                while not stop.is_set():
                    # The helper can die mid-session (see agent log:
                    # screen_capture_error:OSError, then every input
                    # write fails with winerror 232). Restart it in
                    # place instead of leaving a zombie session that
                    # shows a frozen frame and rejects all input.
                    if capture is not None and capture.helper_exited():
                        if helper_restarts >= 5:
                            logging.getLogger(
                                "labguard_client.remote_desktop",
                            ).warning(
                                "Remote Desktop helper died repeatedly; "
                                "ending session",
                            )
                            connection_failed.set()
                            return
                        helper_restarts += 1
                        logging.getLogger(
                            "labguard_client.remote_desktop",
                        ).warning(
                            "Remote Desktop helper exited; restarting "
                            "(attempt %s)",
                            helper_restarts,
                        )
                        clipboard_was_enabled = capture.clipboard_enabled
                        old_capture = capture
                        try:
                            new_capture = await asyncio.to_thread(
                                start_screen_stream_capture,
                                payload["width"],
                                payload["height"],
                                payload["quality"],
                                interactive=True,
                                cancel_event=capture_start_cancelled,
                            )
                        except Exception as restart_error:
                            logging.getLogger(
                                "labguard_client.remote_desktop",
                            ).warning(
                                "Remote Desktop helper restart failed (%s)",
                                type(restart_error).__name__,
                            )
                            await asyncio.sleep(1)
                            continue
                        capture = new_capture
                        if track is not None:
                            track.capture = new_capture
                        last_cursor_state = None
                        last_input_desktop_state = None
                        if clipboard_was_enabled:
                            try:
                                new_capture.send_input_event({
                                    "event_id": str(uuid4()),
                                    "kind": "clipboard.enabled",
                                    "enabled": True,
                                })
                            except Exception:
                                pass
                        try:
                            await asyncio.to_thread(old_capture.stop)
                        except Exception:
                            pass
                        continue
                    if video_transport == "mjpeg" or (
                        input_channel is not None
                        and input_channel.readyState == "open"
                    ):
                        try:
                            cursor_state = capture.cursor_state
                            if cursor_state != last_cursor_state:
                                if video_transport == "mjpeg":
                                    acknowledgement = await send_session_event(
                                        ws,
                                        "client.remote_desktop.cursor",
                                        {
                                            "session_id": str(session_id),
                                            "state": cursor_state,
                                        },
                                        pending,
                                        send_lock,
                                        timeout=10,
                                    )
                                    if acknowledgement.get("accepted"):
                                        last_cursor_state = cursor_state
                                else:
                                    input_channel.send(json.dumps({
                                        "kind": "cursor",
                                        **cursor_state,
                                    }, separators=(",", ":")))
                                    last_cursor_state = cursor_state
                            clipboard_payload = capture.take_clipboard_payload()
                            if clipboard_payload is not None:
                                try:
                                    if video_transport == "mjpeg":
                                        acknowledgement = await send_session_event(
                                            ws,
                                            "client.remote_desktop.clipboard",
                                            {
                                                "session_id": str(session_id),
                                                "text_base64": clipboard_payload,
                                            },
                                            pending,
                                            send_lock,
                                            timeout=10,
                                        )
                                        if not acknowledgement.get("accepted"):
                                            capture.restore_clipboard_payload(clipboard_payload)
                                    else:
                                        input_channel.send(json.dumps({
                                            "kind": "clipboard.changed",
                                            "text_base64": clipboard_payload,
                                        }, separators=(",", ":")))
                                except Exception:
                                    capture.restore_clipboard_payload(clipboard_payload)
                                    raise
                            input_desktop_state = capture.input_desktop_state
                            if input_desktop_state != last_input_desktop_state:
                                desktop_name, desktop_error = input_desktop_state
                                if video_transport == "mjpeg":
                                    acknowledgement = await send_session_event(
                                        ws,
                                        "client.remote_desktop.desktop_state",
                                        {
                                            "session_id": str(session_id),
                                            "name": desktop_name,
                                            "error": desktop_error,
                                        },
                                        pending,
                                        send_lock,
                                        timeout=10,
                                    )
                                    if acknowledgement.get("accepted"):
                                        last_input_desktop_state = input_desktop_state
                                else:
                                    input_channel.send(json.dumps({
                                        "kind": "desktop.state",
                                        "name": desktop_name,
                                        "error": desktop_error,
                                    }, separators=(",", ":")))
                                    last_input_desktop_state = input_desktop_state
                        except Exception as exc:
                            logging.getLogger("labguard_client.remote_desktop").warning(
                                "Could not send Remote Desktop session metadata (%s)",
                                type(exc).__name__,
                            )
                    await asyncio.sleep(0.1)

            async def process_server_input():
                while not stop.is_set():
                    events = await input_queue.get()
                    rejected_events = []
                    for raw_event in events:
                        try:
                            capture.send_input_event(validate_remote_input(raw_event))
                        except (TypeError, ValueError, RuntimeError, OSError) as exc:
                            logging.getLogger("labguard_client.remote_desktop").warning(
                                "Server-relayed Remote Desktop input was rejected (%s)",
                                str(exc)[:96],
                            )
                            event_id = raw_event.get("event_id")
                            if isinstance(event_id, str):
                                rejected_events.append({
                                    "event_id": event_id,
                                    "accepted": False,
                                    "code": str(exc)[:64],
                                })
                    if rejected_events:
                        try:
                            await send_session_event(
                                ws,
                                "client.remote_desktop.input.result",
                                {
                                    "session_id": str(session_id),
                                    "results": rejected_events,
                                },
                                pending,
                                send_lock,
                                timeout=10,
                            )
                        except Exception as exc:
                            logging.getLogger("labguard_client.remote_desktop").warning(
                                "Could not report rejected Remote Desktop input (%s)",
                                type(exc).__name__,
                            )

            async def send_mjpeg_frames():
                frame_number = 0
                consecutive_failures = 0
                try:
                    while not stop.is_set():
                        try:
                            content = await asyncio.to_thread(
                                capture.read_frame,
                            )
                        except Exception:
                            # Helper may be restarting (watchdog in
                            # send_desktop_state); retry instead of
                            # killing the session on the first failure.
                            consecutive_failures += 1
                            if consecutive_failures > 150:
                                raise
                            await asyncio.sleep(0.2)
                            continue
                        consecutive_failures = 0
                        frame_number += 1
                        packet = encode_screen_stream_packet(
                            session_id,
                            frame_number,
                            content,
                        )
                        async with send_lock:
                            await ws.send(packet)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logging.getLogger("labguard_client.remote_desktop").warning(
                        "Remote Desktop MJPEG transport stopped (%s)",
                        type(exc).__name__,
                    )
                    connection_failed.set()

            if video_transport == "mjpeg":
                mjpeg_task = asyncio.create_task(send_mjpeg_frames())
                input_task = asyncio.create_task(process_server_input())
                desktop_state_task = asyncio.create_task(send_desktop_state())
                acknowledgement = await send_session_event(
                    ws,
                    "client.remote_desktop.ready",
                    {"session_id": str(session_id)},
                    pending,
                    send_lock,
                    timeout=15,
                )
                if not acknowledgement.get("accepted"):
                    raise RuntimeError(
                        acknowledgement.get(
                            "reason",
                            "remote_desktop_server_channel_unavailable",
                        ),
                    )
            else:
                @peer_connection.on("connectionstatechange")
                async def on_connection_state_change():
                    if peer_connection.connectionState == "connected":
                        connected.set()
                    elif peer_connection.connectionState == "failed":
                        connection_failed.set()

                offer = await peer_connection.createOffer()
                await peer_connection.setLocalDescription(offer)
                local_description = peer_connection.localDescription
                if local_description is None:
                    raise RuntimeError("remote_desktop_offer_unavailable")
                acknowledgement = await send_session_event(
                    ws,
                    "client.remote_desktop.offer",
                    {
                        "session_id": str(session_id),
                        "type": local_description.type,
                        "sdp": local_description.sdp,
                    },
                    pending,
                    send_lock,
                    timeout=30,
                )
                answer = acknowledgement.get("answer")
                if (
                    not acknowledgement.get("accepted")
                    or not isinstance(answer, dict)
                    or answer.get("type") != "answer"
                    or not isinstance(answer.get("sdp"), str)
                ):
                    raise RuntimeError(
                        acknowledgement.get("reason", "remote_desktop_signaling_rejected"),
                    )
                await peer_connection.setRemoteDescription(
                    RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]),
                )
                desktop_state_task = asyncio.create_task(send_desktop_state())
                connected_wait = asyncio.create_task(connected.wait())
                connection_failed_wait = asyncio.create_task(connection_failed.wait())
                try:
                    connection_events, _pending = await asyncio.wait(
                        {connected_wait, connection_failed_wait},
                        timeout=30,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not connection_events:
                        raise RuntimeError("remote_desktop_connection_timeout")
                    if connection_failed_wait in connection_events:
                        raise RuntimeError("remote_desktop_connection_failed")
                finally:
                    for task in (connected_wait, connection_failed_wait):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(
                        connected_wait,
                        connection_failed_wait,
                        return_exceptions=True,
                    )
            stop_wait = asyncio.create_task(stop.wait())
            failed_wait = asyncio.create_task(connection_failed.wait())
            try:
                completed, _pending = await asyncio.wait(
                    {stop_wait, failed_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if failed_wait in completed and not stop.is_set():
                    raise RuntimeError("remote_desktop_connection_failed")
            finally:
                for task in (stop_wait, failed_wait):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(stop_wait, failed_wait, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Interactive remote desktop stopped (%s): %s",
                type(exc).__name__, str(exc)[:256],
            )
        finally:
            if mjpeg_task is not None:
                mjpeg_task.cancel()
                await asyncio.gather(mjpeg_task, return_exceptions=True)
            if desktop_state_task is not None:
                desktop_state_task.cancel()
                await asyncio.gather(desktop_state_task, return_exceptions=True)
            if input_task is not None:
                input_task.cancel()
                await asyncio.gather(input_task, return_exceptions=True)
            if peer_connection is not None:
                try:
                    await peer_connection.close()
                except Exception as exc:
                    logger.warning(
                        "Remote desktop WebRTC cleanup failed (%s)",
                        type(exc).__name__,
                    )
            if capture is not None:
                try:
                    await asyncio.to_thread(capture.stop)
                except Exception as exc:
                    logger.warning(
                        "Remote desktop capture cleanup failed (%s)",
                        type(exc).__name__,
                    )

    async def remote_desktop_loop():
        active_session_id: str | None = None
        active_task: asyncio.Task | None = None
        active_input_queue: asyncio.Queue[list[dict]] | None = None
        try:
            while not stop.is_set():
                command = await requests.get()
                operation = command["operation"]
                session_id = command["session_id"]
                if operation in {"input", "clipboard"}:
                    if (
                        session_id != active_session_id
                        or active_input_queue is None
                        or active_task is None
                        or active_task.done()
                    ):
                        logger.warning(
                            "Ignored stale Remote Desktop %s command for session %s",
                            operation,
                            session_id,
                        )
                        continue
                    events = (
                        command["events"]
                        if operation == "input"
                        else [{
                            "event_id": str(uuid4()),
                            "kind": "clipboard.enabled",
                            "enabled": command["enabled"],
                        }]
                    )
                    try:
                        active_input_queue.put_nowait(events)
                    except asyncio.QueueFull:
                        logger.warning(
                            "Dropped Remote Desktop input because the endpoint queue is full",
                        )
                    continue
                if operation == "stop":
                    logger.info(
                        "Remote Desktop stop received for session %s",
                        session_id,
                    )
                    if session_id == active_session_id and active_task is not None:
                        active_task.cancel()
                        await asyncio.gather(active_task, return_exceptions=True)
                        active_task = None
                        active_session_id = None
                        active_input_queue = None
                        logger.info(
                            "Remote Desktop session %s stopped",
                            session_id,
                        )
                    elif session_id != active_session_id:
                        logger.info(
                            "Ignored stale Remote Desktop stop for session %s",
                            session_id,
                        )
                    continue
                if active_task is not None and not active_task.done():
                    logger.warning(
                        "Ignored Remote Desktop start for session %s while "
                        "session %s is still active",
                        session_id,
                        active_session_id,
                    )
                    continue
                active_session_id = session_id
                active_input_queue = asyncio.Queue(maxsize=128)
                active_task = asyncio.create_task(
                    run_remote_desktop(command, active_input_queue),
                )
        finally:
            if active_task is not None and not active_task.done():
                active_task.cancel()
                await asyncio.gather(active_task, return_exceptions=True)

    await remote_desktop_loop()
