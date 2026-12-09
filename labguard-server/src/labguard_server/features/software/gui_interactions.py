"""Persistence and validation for human-approved installer UI decisions."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from labguard_server.core.models import (
    Device,
    FileUpload,
    GuiActionKnowledge,
    GuiInteractionRequest,
    SoftwareJob,
    now_utc,
)
from labguard_server.core.schemas import (
    GuiActionKnowledgeUpdateIn,
    GuiActionResultIn,
    GuiInteractionAction,
    GuiInteractionDecisionIn,
    GuiObservationIn,
)

REQUEST_TTL = timedelta(minutes=10)
logger = logging.getLogger("labguard_server.gui_interactions")
_INTERACTIVE_TYPES = {"button", "checkbox", "radiobutton", "edit"}
_INSTALLER_IDENTITY_KEYS = (
    "operation", "package_id", "display_name", "publisher", "version",
    "sha256", "entry_key", "architecture",
    "installation_scope", "uninstaller_type",
)
_CACHE_VERSION_RE = re.compile(r"\b(?:v)?\d+(?:\.\d+){1,3}(?:[-+][a-z0-9.-]+)?\b", re.I)
_CACHE_DATE_RE = re.compile(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b")


def gui_log_json(value: object) -> str:
    """Serialize structured GUI content for server logs."""
    return json.dumps(value, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=True, default=str)


def _read_json(value: str | None) -> dict:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _captured_selection_state(value: object, control_type: str) -> str:
    kind = control_type.casefold()
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        numeric = int(value)
    elif isinstance(value, (int, float)) and value in {0, 1, 2}:
        numeric = int(value)
    else:
        numeric = None
    if numeric is not None:
        if kind == "checkbox":
            return {0: "unchecked", 1: "checked", 2: "indeterminate"}[numeric]
        return {0: "not selected", 1: "selected", 2: "indeterminate"}[numeric]

    normalized = re.sub(r"[_.\s]+", " ", str(value).strip().casefold())
    normalized = re.sub(r"\s*\(\s*[012]\s*\)\s*$", "", normalized)
    normalized = re.sub(
        r"^(?:toggle state|togglestate|togglepattern|selection item state)\s*", "", normalized
    )
    if normalized in {"0", "false", "off", "unchecked", "not selected", "unselected"}:
        return "unchecked" if kind == "checkbox" else "not selected"
    if normalized in {"1", "true", "on", "checked", "selected"}:
        return "checked" if kind == "checkbox" else "selected"
    if normalized in {"2", "mixed", "indeterminate"}:
        return "indeterminate"
    return "unknown"


def _normalized_installer_identity(identity: dict) -> dict[str, str]:
    if not isinstance(identity, dict):
        return {}
    return {
        key: " ".join(str(identity[key]).split()).casefold()
        for key in _INSTALLER_IDENTITY_KEYS
        if identity.get(key) is not None
    }


def _cache_context_matches(saved: dict, current: dict) -> bool:
    return (
        saved.get("ui_signature") == current.get("ui_signature")
        and _normalized_installer_identity(saved.get("installer_identity", {}))
        == _normalized_installer_identity(current.get("installer_identity", {}))
    )


def _normalized_cache_text(value: object) -> str:
    text = " ".join(str(value or "").split()).casefold()
    text = _CACHE_DATE_RE.sub("{date}", text)
    text = _CACHE_VERSION_RE.sub("{version}", text)
    return text[:500]


def _gui_transition_signature(snapshot: dict) -> str:
    """Hash accessible page text and interactive state for action validation."""
    component_tree = snapshot.get("component_tree")
    if not isinstance(component_tree, dict):
        return ""

    surface: list[dict] = []
    visited = 0

    def visit(component: dict, depth: int = 0) -> None:
        nonlocal visited
        visited += 1
        if visited > 1000 or depth > 20:
            return
        control_type = str(component.get("type") or "unknown").casefold()
        if control_type in {"scrollbar", "titlebar", "menubar", "menuitem"}:
            return
        if control_type in {"text", "button", "checkbox", "radiobutton", "progressbar"}:
            item = {
                "type": control_type,
                "label": _normalized_cache_text(component.get("text") or component.get("name")),
            }
            if control_type in {"button", "checkbox", "radiobutton"}:
                item["enabled"] = component.get("enabled", "unknown")
            if control_type in {"checkbox", "radiobutton"}:
                item["state"] = _captured_selection_state(
                    component.get("selection_state"), control_type) or "unknown"
            if control_type == "progressbar":
                item["progress"] = component.get("progress")
            if (item["label"] or control_type in {"checkbox", "radiobutton", "progressbar"}
                    or item.get("enabled") is not None):
                surface.append(item)
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child, depth + 1)

    visit(component_tree)
    title = snapshot.get("title") or snapshot.get("window_title") or ""
    payload = {
        "version": 1,
        "title": _normalized_cache_text(title),
        "surface": surface,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _gui_signature_controls(component_tree: dict) -> dict[str, list[dict]]:
    controls: dict[str, list[dict]] = {"buttons": [], "radios": [], "checkboxes": []}
    visited = 0

    def visit(component: dict, depth: int = 0) -> None:
        nonlocal visited
        visited += 1
        if visited > 1000 or depth > 20:
            return
        control_type = str(component.get("type") or "Unknown").casefold()
        # Scrollbars and title/menu chrome contain arrow buttons but do not
        # represent choices on the installer page.
        if control_type in {"scrollbar", "titlebar", "menubar", "menuitem"}:
            return
        label = _normalized_cache_text(component.get("text") or component.get("name"))
        if control_type == "button":
            controls["buttons"].append({"label": label})
        elif control_type == "radiobutton":
            controls["radios"].append({
                "label": label,
                "state": _captured_selection_state(
                    component.get("selection_state"), "RadioButton"),
            })
        elif control_type == "checkbox":
            controls["checkboxes"].append({"label": label})
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child, depth + 1)

    visit(component_tree)
    return controls


def _gui_signature_heading(component_tree: dict, title: str) -> str:
    normalized_title = _normalized_cache_text(title)
    candidates: list[str] = []

    def visit(component: dict, ancestors: tuple[str, ...] = (), depth: int = 0) -> None:
        if depth > 20:
            return
        control_type = str(component.get("type") or "Unknown").casefold()
        if control_type == "text" and not any(
                ancestor in {
                    "titlebar", "menubar", "menuitem", "edit", "combobox", "progressbar",
                }
                for ancestor in ancestors):
            label = component.get("text") or component.get("name")
            normalized = _normalized_cache_text(label)
            contains_windows_path = bool(re.search(
                r"(?:\b[a-z]:[\\/]|\\\\[^\s\\]+\\)", str(label or ""), re.I))
            contains_progress = bool(re.search(r"\b\d{1,3}(?:\.\d+)?\s*%", str(label or "")))
            if (normalized and normalized != normalized_title and not contains_windows_path
                    and not contains_progress):
                candidates.append(normalized)
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child, (*ancestors, control_type), depth + 1)

    visit(component_tree)
    if not candidates:
        return ""
    counts: dict[str, int] = {}
    for candidate in candidates:
        counts[candidate] = counts.get(candidate, 0) + 1
    return next((item for item in candidates if counts[item] == 1), candidates[0])


def gui_ui_fingerprint(identity: dict, snapshot: dict, *, log_context: dict | None = None) -> str:
    """Compute the server-owned identity for an installer UI page."""
    component_tree = snapshot.get("component_tree")
    if not isinstance(component_tree, dict):
        raise ValueError("GUI snapshot has no component tree")
    operation = str(identity.get("operation") or "INSTALL").casefold()
    artifact_identity = {
        "operation": operation,
        "package_id": _normalized_cache_text(identity.get("package_id")),
        "sha256": str(identity.get("sha256") or "").casefold(),
    }
    if operation == "uninstall":
        artifact_identity.update({
            "entry_key": _normalized_cache_text(identity.get("entry_key")),
            "version": _normalized_cache_text(identity.get("version")),
            "architecture": _normalized_cache_text(identity.get("architecture")),
            "installation_scope": _normalized_cache_text(identity.get("installation_scope")),
            "uninstaller_type": _normalized_cache_text(identity.get("uninstaller_type")),
        })
    title = snapshot.get("title") or snapshot.get("window_title") or ""
    payload = {
        "version": 2,
        "artifact": artifact_identity,
        "title": _normalized_cache_text(title),
        "heading": _gui_signature_heading(component_tree, title),
        "window_name": _normalized_cache_text(component_tree.get("name")),
        "controls": _gui_signature_controls(component_tree),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    if log_context is not None:
        logger.info(
            "GUI fingerprint computed context=%s content_used_for_hash=%s sha256=%s",
            gui_log_json(log_context), encoded, fingerprint,
        )
    return fingerprint


def _compatible_cached_action(
        db: Session, observation: GuiObservationIn, context: dict) -> dict | None:
    identity = context.get("installer_identity", {})
    if isinstance(identity, dict) and identity.get("operation") == "UNINSTALL":
        return None
    digest = identity.get("sha256") if isinstance(identity, dict) else None
    if not digest:
        return None

    candidates = db.scalars(select(GuiActionKnowledge).where(
        GuiActionKnowledge.validation_status == "VALID",
        GuiActionKnowledge.context_json.ilike(f"%{digest}%"),
    ).order_by(func.coalesce(
        GuiActionKnowledge.last_used_at, GuiActionKnowledge.created_at).desc()
    ).limit(100).with_for_update()).all()
    now = now_utc()
    for candidate in candidates:
        valid_until = candidate.valid_until
        if valid_until is not None and valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=timezone.utc)
        if valid_until is not None and valid_until <= now:
            continue
        saved_context = _read_json(candidate.context_json)
        saved_identity = saved_context.get("installer_identity", {})
        saved_identity_normalized = _normalized_installer_identity(saved_identity)
        current_identity_normalized = _normalized_installer_identity(identity)
        if (not saved_identity_normalized
                or any(current_identity_normalized.get(key) != value
                       for key, value in saved_identity_normalized.items())
                or saved_identity_normalized.get("sha256") != digest):
            continue
        request = db.scalar(select(GuiInteractionRequest).where(
            GuiInteractionRequest.fingerprint == candidate.fingerprint,
            GuiInteractionRequest.status == "VALIDATED",
        ).order_by(GuiInteractionRequest.created_at.desc()).limit(1))
        if (request is None or gui_ui_fingerprint(
                identity, _read_json(request.snapshot_json))
                != context.get("ui_signature")):
            continue

        action = _read_json(candidate.action_json)
        fingerprint = context.get("ui_signature")
        action["ui_signature"] = fingerprint
        if not _valid_cached_response(observation.snapshot, fingerprint, action):
            continue
        action = _compact_gui_action_sequence(action)

        # Promote a previously saved signature to the current format after the
        # old action and its original page have both been verified against this capture.
        candidate.fingerprint = fingerprint
        candidate.context_json = json.dumps(context, separators=(",", ":"), sort_keys=True)
        candidate.action_json = json.dumps(action, separators=(",", ":"), sort_keys=True)
        candidate.success_count += 1
        candidate.last_used_at = now
        request.fingerprint = fingerprint
        db.commit()
        return action
    return None


def _snapshot_interactive_controls(snapshot: dict) -> list[dict]:
    result: list[dict] = []

    def visit(component: dict) -> None:
        control_type = component.get("type")
        if str(control_type).casefold() in _INTERACTIVE_TYPES:
            if control_type == "Button":
                enabled = component.get("enabled")
                current_state = "enabled" if enabled is True else "disabled"
            elif control_type == "Edit":
                enabled = component.get("enabled")
                current_state = "enabled" if enabled is True else "disabled"
            else:
                current_state = _captured_selection_state(
                    component.get("selection_state"), str(control_type)
                )
            result.append({
                "control_id": component.get("control_id"),
                "control_type": control_type,
                "text": "" if control_type == "Edit" else (
                    component.get("text") or component.get("name") or ""),
                "current_state": current_state,
                "enabled": component.get("enabled"),
            })
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child)

    tree = snapshot.get("component_tree")
    if isinstance(tree, dict):
        visit(tree)
    return result


def _ordered_action_matches(sequence: list[GuiInteractionAction],
                            expected: list[dict]) -> list[tuple[GuiInteractionAction, dict]] | None:
    if not sequence:
        return []
    if len(sequence) > len(expected):
        return None
    expected_by_id = {
        control["control_id"]: (index, control)
        for index, control in enumerate(expected)
        if isinstance(control.get("control_id"), str) and control["control_id"]
    }
    if len(expected_by_id) != len(expected):
        return None

    matches = []
    last_expected_index = -1
    for sequence_index, action in enumerate(sequence, 1):
        match = expected_by_id.get(action.control_id)
        if match is None:
            return None
        expected_index, control = match
        if (expected_index <= last_expected_index
                or action.sequence != sequence_index
                or any(getattr(action, field) != control[field]
                       for field in ("control_id", "control_type", "text"))):
            return None
        matches.append((action, control))
        last_expected_index = expected_index
    return matches


def _validate_decision(snapshot: dict, signature: str,
                       decision: GuiInteractionDecisionIn,
                       *, reason: str) -> None:
    expected = _snapshot_interactive_controls(snapshot)
    actual = decision.interaction_sequence
    if decision.ui_signature != signature:
        raise HTTPException(status_code=409, detail={
            "code": "gui_interaction_signature_mismatch",
            "message": "This installer page has changed; review the latest capture.",
        })
    matches = _ordered_action_matches(actual, expected)
    if matches is None:
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_control_mismatch",
            "message": "Actions must refer to distinct captured controls in their original order.",
        })
    for action, control in matches:
        if control["enabled"] is False and action.action != "none":
            raise HTTPException(status_code=422, detail={
                "code": "gui_interaction_disabled_control",
                "message": "Disabled installer controls cannot be selected for automation.",
            })
        if action.current_state != control["current_state"]:
            raise HTTPException(status_code=422, detail={
                "code": "gui_interaction_control_mismatch",
                "message": "The selected control state does not match the captured installer page.",
            })
    actionable = [item for item in actual if item.action != "none"]
    button_clicks = [
        item for item in actionable
        if item.control_type == "Button" and item.action == "click"
    ]
    if len(button_clicks) > 1:
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_multiple_button_clicks",
            "message": "Select at most one button click; the client runs it after the other selected actions.",
        })
    if button_clicks and not decision.expected_transition:
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_transition_required",
            "message": "Button clicks require transition validation.",
        })
    if (decision.status == "approved"
            and not actionable
            and reason != "waiting_idle"):
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_action_required",
            "message": "Select an action or request manual interaction.",
        })


def _valid_cached_response(snapshot: dict, fingerprint: str, action: dict) -> bool:
    try:
        sequence = action.get("interaction_sequence")
        if (action.get("schema_version") != 1
                or action.get("status") != "approved"
                or action.get("ui_signature") != fingerprint
                or type(action.get("expected_transition")) is not bool
                or not isinstance(sequence, list)):
            return False
        expected = _snapshot_interactive_controls(snapshot)
        parsed = [GuiInteractionAction.model_validate(item) for item in sequence]
        if any(item.control_type == "Edit" or item.action == "set_text" for item in parsed):
            return False
        matches = _ordered_action_matches(parsed, expected)
        if matches is None:
            return False
        for item, control in matches:
            if control["enabled"] is False and item.action != "none":
                return False
            if item.control_type == "Button" and item.current_state != control["current_state"]:
                return False
            if (item.control_type == "CheckBox" and item.action == "set_state"
                    and control["current_state"] not in {"checked", "unchecked"}):
                return False
            if (item.control_type == "RadioButton" and item.action == "select"
                    and control["current_state"] not in {"selected", "not selected"}):
                return False
        actionable = [item for item in parsed if item.action != "none"]
        button_clicks = [
            item for item in actionable
            if item.control_type == "Button" and item.action == "click"
        ]
        if len(button_clicks) > 1:
            return False
        if button_clicks:
            return action["expected_transition"] is True
        return bool(actionable)
    except (TypeError, ValueError, KeyError):
        return False


def _compact_gui_action_sequence(action: dict) -> dict:
    sequence = action.get("interaction_sequence")
    if not isinstance(sequence, list) or any(not isinstance(item, dict) for item in sequence):
        return action
    active = [item for item in sequence if item.get("action") != "none"]
    return {
        **action,
        "interaction_sequence": [
            {**item, "sequence": index}
            for index, item in enumerate(active, 1)
        ],
    }


def handle_observation(db: Session, device_id: UUID,
                       observation: GuiObservationIn) -> dict:
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == observation.job_id,
        SoftwareJob.device_id == device_id,
    ).with_for_update())
    if job is None or job.package_manager != "GUI" or job.action not in {"INSTALL", "UNINSTALL"}:
        raise HTTPException(status_code=409, detail={
            "code": "gui_job_unavailable",
            "message": "This GUI software job is not active.",
        })
    if job.status != "RUNNING":
        raise HTTPException(status_code=409, detail={
            "code": "gui_job_not_running",
            "message": "Human decisions are accepted only while the GUI software job is running.",
        })

    identity = dict(observation.installer_identity)
    if identity.get("operation", job.action) != job.action:
        raise HTTPException(status_code=409, detail={
            "code": "gui_operation_mismatch",
            "message": "The observed GUI operation does not match the active software job.",
        })
    if job.action == "INSTALL":
        upload = db.get(FileUpload, job.installer_file_id) if job.installer_file_id else None
        if (upload is None or upload.status != "UPLOADED" or not upload.sha256
                or identity.get("package_id") != job.package_id
                or identity.get("sha256") != upload.sha256
                or identity.get("filename") != upload.original_filename):
            raise HTTPException(status_code=409, detail={
                "code": "gui_installer_identity_mismatch",
                "message": "The observed installer does not match the approved uploaded file.",
            })
        identity.update({
            "operation": "INSTALL",
            "package_id": job.package_id,
            "filename": upload.original_filename,
            "sha256": upload.sha256,
        })
    else:
        target = _read_json(job.gui_target_json)
        if (identity.get("package_id") != job.package_id
                or identity.get("entry_key") != target.get("entry_key")
                or str(identity.get("display_name") or "").casefold()
                != str(target.get("name") or "").casefold()
                or identity.get("publisher") != target.get("publisher")
                or identity.get("version") != target.get("version")
                or identity.get("architecture") != target.get("architecture")
                or identity.get("installation_scope") != target.get("installation_scope")
                or identity.get("uninstaller_type") != target.get("uninstaller_type")):
            raise HTTPException(status_code=409, detail={
                "code": "gui_uninstall_identity_mismatch",
                "message": "The observed uninstaller does not match the selected installed application.",
            })
        identity.update({
            "operation": "UNINSTALL",
            "package_id": job.package_id,
            "entry_key": target["entry_key"],
            "display_name": target["name"],
            "publisher": target.get("publisher"),
            "version": target.get("version"),
            "architecture": target.get("architecture"),
            "installation_scope": target["installation_scope"],
            "uninstaller_type": target["uninstaller_type"],
        })

    log_context = {
        "device_id": str(device_id),
        "job_id": str(observation.job_id),
        "session_id": str(observation.session_id),
        "capture_id": observation.capture_id,
        "reason": observation.reason,
    }
    received_content = {
        **log_context,
        "installer_identity": identity,
        "snapshot": observation.snapshot,
    }
    logger.info("GUI observation received content=%s", gui_log_json(received_content))
    fingerprint = gui_ui_fingerprint(
        identity, observation.snapshot, log_context=log_context)

    context = {
        "ui_signature": fingerprint,
        "installer_identity": identity,
    }
    if job.action == "INSTALL" and observation.reason == "unfamiliar_ui":
        knowledge = db.scalar(select(GuiActionKnowledge).where(
            GuiActionKnowledge.fingerprint == fingerprint,
        ).with_for_update())
        if knowledge is not None:
            valid_until = knowledge.valid_until
            if valid_until is not None and valid_until.tzinfo is None:
                valid_until = valid_until.replace(tzinfo=timezone.utc)
            saved_context = _read_json(knowledge.context_json)
            action = _read_json(knowledge.action_json)
            if (knowledge.validation_status == "VALID"
                    and (valid_until is None or valid_until > now_utc())
                    and _cache_context_matches(saved_context, context)
                    and _valid_cached_response(
                        observation.snapshot, fingerprint, action)):
                action = _compact_gui_action_sequence(action)
                knowledge.action_json = json.dumps(
                    action, separators=(",", ":"), sort_keys=True)
                knowledge.success_count += 1
                knowledge.last_used_at = now_utc()
                db.commit()
                return {
                    "kind": "CACHED",
                    "fingerprint": fingerprint,
                    "interaction": action,
                }
            if knowledge.validation_status == "VALID":
                knowledge.validation_status = "INVALID"
                knowledge.failure_count += 1
        else:
            action = _compatible_cached_action(db, observation, context)
            if action is not None:
                return {
                    "kind": "CACHED",
                    "fingerprint": fingerprint,
                    "interaction": action,
                }

    existing = db.scalar(select(GuiInteractionRequest).where(
        GuiInteractionRequest.job_id == observation.job_id,
        GuiInteractionRequest.session_id == str(observation.session_id),
        GuiInteractionRequest.capture_id == observation.capture_id,
    ).with_for_update())
    if existing is not None:
        if existing.fingerprint != fingerprint:
            raise HTTPException(status_code=409, detail={
                "code": "gui_capture_conflict",
                "message": "This capture identifier was already used for a different page.",
            })
        if existing.status == "RESPONDED" and existing.decision_json:
            decision = _read_json(existing.decision_json)
            return {
                "kind": "DECISION",
                "request_id": str(existing.id),
                "fingerprint": fingerprint,
                "interaction": decision,
            }
        return {"kind": "MANUAL", "request_id": str(existing.id),
                "fingerprint": fingerprint}

    now = now_utc()
    job_expiry = job.expires_at
    if job_expiry.tzinfo is None:
        job_expiry = job_expiry.replace(tzinfo=timezone.utc)
    expires_at = min(job_expiry, now + REQUEST_TTL)
    request = GuiInteractionRequest(
        id=uuid4(),
        job_id=job.id,
        device_id=device_id,
        session_id=str(observation.session_id),
        capture_id=observation.capture_id,
        fingerprint=fingerprint,
        request_reason=observation.reason,
        installer_identity_json=json.dumps(
            identity, separators=(",", ":"), sort_keys=True),
        snapshot_json=json.dumps(
            observation.snapshot, separators=(",", ":"), ensure_ascii=True),
        status="PENDING",
        created_at=now,
        expires_at=expires_at,
    )
    db.add(request)
    db.commit()
    return {"kind": "MANUAL", "request_id": str(request.id),
            "fingerprint": fingerprint}


def expire_interaction_requests(db: Session) -> None:
    now = now_utc()
    rows = db.scalars(select(GuiInteractionRequest).where(
        GuiInteractionRequest.status == "PENDING",
        GuiInteractionRequest.expires_at <= now,
    ).with_for_update()).all()
    for row in rows:
        row.status = "EXPIRED"
    if rows:
        db.commit()


def interaction_request_out(row: GuiInteractionRequest) -> dict:
    return {
        "id": str(row.id),
        "job_id": str(row.job_id),
        "device_id": str(row.device_id),
        "session_id": row.session_id,
        "capture_id": row.capture_id,
        "ui_signature": row.fingerprint,
        "reason": row.request_reason,
        "installer_identity": _read_json(row.installer_identity_json),
        "snapshot": _read_json(row.snapshot_json),
        "status": row.status,
        "created_at": row.created_at.isoformat(),
        "expires_at": row.expires_at.isoformat(),
        "answered_at": row.answered_at.isoformat() if row.answered_at else None,
    }


def submit_decision(db: Session, request_id: UUID, admin_id: UUID,
                    decision: GuiInteractionDecisionIn) -> GuiInteractionRequest:
    row = db.scalar(select(GuiInteractionRequest).where(
        GuiInteractionRequest.id == request_id,
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail={
            "code": "gui_interaction_not_found",
            "message": "The installer interaction request was not found.",
        })
    now = now_utc()
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if row.status == "PENDING" and expires_at <= now:
        row.status = "EXPIRED"
        db.commit()
        raise HTTPException(status_code=409, detail={
            "code": "gui_interaction_expired",
            "message": "The installer interaction request has expired.",
        })
    if row.status != "PENDING":
        raise HTTPException(status_code=409, detail={
            "code": "gui_interaction_already_resolved",
            "message": "This installer interaction request is no longer pending.",
        })
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == row.job_id,
        SoftwareJob.device_id == row.device_id,
    ).with_for_update())
    if job is None or job.status != "RUNNING":
        raise HTTPException(status_code=409, detail={
            "code": "gui_job_not_running",
            "message": "The installer job is no longer waiting for a decision.",
        })
    if (decision.request_id != row.id or decision.job_id != row.job_id
            or decision.session_id != UUID(row.session_id)
            or decision.capture_id != row.capture_id):
        raise HTTPException(status_code=409, detail={
            "code": "gui_interaction_request_mismatch",
            "message": "The decision does not belong to this installer capture.",
        })
    snapshot = _read_json(row.snapshot_json)
    _validate_decision(snapshot, row.fingerprint, decision, reason=row.request_reason)
    persisted_decision = decision.model_dump(mode="json")
    transient_input = any(item.action == "set_text"
                          for item in decision.interaction_sequence)
    if transient_input:
        for item in persisted_decision["interaction_sequence"]:
            if item.get("action") == "set_text":
                item.pop("text_value", None)
        persisted_decision["transient_input"] = True
    row.decision_json = json.dumps(persisted_decision,
                                   separators=(",", ":"), sort_keys=True)
    row.status = "RESPONDED"
    row.requested_by = admin_id
    row.answered_at = now
    db.commit()
    return row


def reset_transient_decision(db: Session, request_id: UUID) -> bool:
    """Reopen a text-entry decision after it could not be delivered live."""
    row = db.scalar(select(GuiInteractionRequest).where(
        GuiInteractionRequest.id == request_id,
    ).with_for_update())
    if row is None or row.status != "RESPONDED":
        return False
    decision = _read_json(row.decision_json)
    if decision.get("transient_input") is not True:
        return False
    row.status = "PENDING"
    row.decision_json = None
    row.requested_by = None
    row.answered_at = None
    db.commit()
    return True


def _save_validated_knowledge(db: Session, row: GuiInteractionRequest,
                              decision: dict) -> None:
    if (decision.get("status") != "approved"
            or decision.get("transient_input") is True
            or any(isinstance(item, dict) and (
                item.get("control_type") == "Edit" or item.get("action") == "set_text")
                   for item in decision.get("interaction_sequence", []))):
        return
    sequence = decision.get("interaction_sequence")
    if not isinstance(sequence, list) or not any(
            isinstance(item, dict) and item.get("action") != "none" for item in sequence):
        return
    fingerprint = row.fingerprint
    knowledge = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint,
    ).with_for_update())
    baseline_snapshot = _read_json(row.snapshot_json)
    context = {
        "ui_signature": fingerprint,
        "installer_identity": _read_json(row.installer_identity_json),
        "transition_signature": _gui_transition_signature(baseline_snapshot),
    }
    action = {
        key: decision[key]
        for key in ("schema_version", "status", "ui_signature",
                    "expected_transition", "interaction_sequence")
    }
    now = now_utc()
    if knowledge is None:
        knowledge = GuiActionKnowledge(
            fingerprint=fingerprint,
            context_json=json.dumps(context, separators=(",", ":"), sort_keys=True),
            action_json=json.dumps(action, separators=(",", ":"), sort_keys=True),
            validation_status="VALID",
            success_count=1,
            failure_count=0,
            created_at=now,
            last_used_at=now,
        )
        db.add(knowledge)
    else:
        knowledge.context_json = json.dumps(context, separators=(",", ":"), sort_keys=True)
        knowledge.action_json = json.dumps(action, separators=(",", ":"), sort_keys=True)
        knowledge.validation_status = "VALID"
        knowledge.success_count += 1
        knowledge.last_used_at = now
        knowledge.valid_until = None


def record_action_result(db: Session, device_id: UUID,
                         result: GuiActionResultIn) -> dict:
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == result.job_id,
        SoftwareJob.device_id == device_id,
    ).with_for_update())
    if job is None or job.package_manager != "GUI" or job.status != "RUNNING":
        return {"accepted": False, "reason": "gui_job_unavailable"}
    request = None
    decision: dict = {}
    if result.request_id is not None:
        request = db.scalar(select(GuiInteractionRequest).where(
            GuiInteractionRequest.id == result.request_id,
            GuiInteractionRequest.device_id == device_id,
            GuiInteractionRequest.job_id == result.job_id,
        ).with_for_update())
        if (request is None or request.fingerprint != result.fingerprint
                or request.status != "RESPONDED"
                or (result.session_id is not None
                    and request.session_id != str(result.session_id))):
            return {"accepted": False, "reason": "gui_interaction_request_mismatch"}
        decision = _read_json(request.decision_json)
    else:
        decision = {}

    transient_input = decision.get("transient_input") is True
    knowledge = None if transient_input else db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == result.fingerprint,
    ).with_for_update())
    expected_transition = None
    identity: dict = {}
    if request is not None:
        expected_transition = decision.get("expected_transition")
        identity = _read_json(request.installer_identity_json)
    elif knowledge is not None:
        expected_transition = _read_json(knowledge.action_json).get("expected_transition")
        identity = _read_json(knowledge.context_json).get("installer_identity", {})
    if (expected_transition is not None
            and expected_transition != result.expected_transition):
        return {"accepted": False, "reason": "gui_transition_result_mismatch"}
    if result.success and result.expected_transition:
        if result.post_snapshot is None:
            return {"accepted": False, "reason": "gui_transition_not_observed"}
        post_transition_signature = _gui_transition_signature(result.post_snapshot)
        if request is not None:
            before_snapshot = _read_json(request.snapshot_json)
            before_transition_signature = _gui_transition_signature(before_snapshot)
            if (not before_transition_signature
                    or before_transition_signature == post_transition_signature):
                return {"accepted": False, "reason": "gui_transition_not_observed"}
        else:
            saved_context = _read_json(knowledge.context_json) if knowledge is not None else {}
            before_transition_signature = saved_context.get("transition_signature")
            if isinstance(before_transition_signature, str) and before_transition_signature:
                if before_transition_signature == post_transition_signature:
                    return {"accepted": False, "reason": "gui_transition_not_observed"}
            elif (not identity
                    or gui_ui_fingerprint(identity, result.post_snapshot) == result.fingerprint):
                return {"accepted": False, "reason": "gui_transition_not_observed"}
    if request is not None:
        request.result_json = json.dumps(result.model_dump(mode="json"), separators=(",", ":"))
        if decision.get("status") == "ignored" and result.success:
            request.status = "IGNORED"
            request.validated_at = None
        else:
            request.status = "VALIDATED" if result.success else "FAILED"
            request.validated_at = now_utc() if result.success else None
    if result.success:
        if request is not None and job.action == "INSTALL":
            _save_validated_knowledge(db, request, decision)
        elif knowledge is not None and job.action == "INSTALL":
            knowledge.success_count += 1
            knowledge.last_used_at = now_utc()
    elif knowledge is not None and job.action == "INSTALL":
        knowledge.failure_count += 1
        knowledge.validation_status = "INVALID"
    db.commit()
    return {"accepted": True, "validated": result.success}


def list_interaction_requests(db: Session, *, status: str | None = None,
                              device_id: UUID | None = None,
                              limit: int = 50) -> list[dict]:
    expire_interaction_requests(db)
    query = select(GuiInteractionRequest)
    if status is not None:
        query = query.where(GuiInteractionRequest.status == status)
    if device_id is not None:
        query = query.where(GuiInteractionRequest.device_id == device_id)
    rows = db.scalars(
        query.order_by(GuiInteractionRequest.created_at.desc()).limit(limit)
    ).all()
    return [interaction_request_out(row) for row in rows]


def gui_action_knowledge_out(row: GuiActionKnowledge) -> dict:
    context = _read_json(row.context_json)
    return {
        "fingerprint": row.fingerprint,
        "installer_identity": context.get("installer_identity", {}),
        "action": _read_json(row.action_json),
        "validation_status": row.validation_status,
        "success_count": row.success_count,
        "failure_count": row.failure_count,
        "created_at": row.created_at.isoformat(),
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
    }


def list_gui_action_knowledge(db: Session, *, limit: int = 100,
                              offset: int = 0, search: str | None = None) -> dict:
    conditions = []
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(or_(
            GuiActionKnowledge.fingerprint.ilike(pattern),
            GuiActionKnowledge.context_json.ilike(pattern),
            GuiActionKnowledge.action_json.ilike(pattern),
        ))
    filtered = select(func.count()).select_from(GuiActionKnowledge).where(*conditions)
    total = db.scalar(filtered) or 0
    all_total = db.scalar(select(func.count()).select_from(GuiActionKnowledge)) or 0
    query = select(GuiActionKnowledge).where(*conditions)
    rows = db.scalars(
        query
        .order_by(func.coalesce(
            GuiActionKnowledge.last_used_at, GuiActionKnowledge.created_at).desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return {
        "items": [gui_action_knowledge_out(row) for row in rows],
        "total": total,
        "all_total": all_total,
    }


def update_gui_action_knowledge(
        db: Session, fingerprint: str,
        update: GuiActionKnowledgeUpdateIn) -> dict:
    row = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint,
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail={
            "code": "gui_cache_entry_not_found",
            "message": "Saved installer interaction not found.",
        })
    if update.ui_signature != fingerprint:
        raise HTTPException(status_code=409, detail={
            "code": "gui_cache_signature_mismatch",
            "message": "The edited decision must keep this entry's screen signature.",
        })

    request = db.scalar(select(GuiInteractionRequest).where(
        GuiInteractionRequest.fingerprint == fingerprint,
        GuiInteractionRequest.status == "VALIDATED",
    ).order_by(GuiInteractionRequest.created_at.desc()).limit(1))
    snapshot = _read_json(request.snapshot_json) if request is not None else {}
    action = update.model_dump(mode="json")
    if not _valid_cached_response(snapshot, fingerprint, action):
        raise HTTPException(status_code=422, detail={
            "code": "gui_cache_decision_invalid",
            "message": "The edited actions do not match a validated capture for this screen.",
        })

    row.action_json = json.dumps(action, separators=(",", ":"), sort_keys=True)
    row.validation_status = "VALID"
    row.valid_until = None
    db.flush()
    return gui_action_knowledge_out(row)


def delete_gui_action_knowledge(db: Session, fingerprint: str) -> None:
    row = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint,
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail={
            "code": "gui_cache_entry_not_found",
            "message": "Saved installer interaction not found.",
        })
    db.delete(row)


def clear_gui_action_knowledge(db: Session) -> int:
    rows = db.scalars(select(GuiActionKnowledge).with_for_update()).all()
    count = len(rows)
    for row in rows:
        db.delete(row)
    return count


def pending_actions_for_device(db: Session, device_id: UUID) -> list[dict]:
    rows = db.scalars(select(GuiInteractionRequest).where(
        GuiInteractionRequest.device_id == device_id,
        GuiInteractionRequest.status == "RESPONDED",
        GuiInteractionRequest.expires_at > now_utc(),
    ).order_by(GuiInteractionRequest.answered_at)).all()
    result = []
    for row in rows:
        decision = _read_json(row.decision_json)
        if decision and decision.get("transient_input") is not True:
            decision = _compact_gui_action_sequence(decision)
            result.append({
                "request_id": str(row.id),
                "job_id": str(row.job_id),
                "session_id": row.session_id,
                "capture_id": row.capture_id,
                "ui_signature": row.fingerprint,
                "decision": decision,
            })
    return result
