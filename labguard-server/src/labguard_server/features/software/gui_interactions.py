"""Persistence and validation for human-approved installer UI decisions."""
from __future__ import annotations

import json
from datetime import timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.core.models import (
    Device,
    GuiActionKnowledge,
    GuiInteractionRequest,
    SoftwareJob,
    now_utc,
)
from labguard_server.core.schemas import (
    GuiActionResultIn,
    GuiInteractionAction,
    GuiInteractionDecisionIn,
    GuiObservationIn,
)

REQUEST_TTL = timedelta(minutes=10)
_INTERACTIVE_TYPES = {"button", "checkbox", "radiobutton"}


def _read_json(value: str | None) -> dict:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _snapshot_interactive_controls(snapshot: dict) -> list[dict]:
    result: list[dict] = []

    def visit(component: dict) -> None:
        control_type = component.get("type")
        if str(control_type).casefold() in _INTERACTIVE_TYPES:
            if control_type == "Button":
                enabled = component.get("enabled")
                current_state = "enabled" if enabled is True else "disabled"
            else:
                current_state = str(component.get("selection_state") or "unknown")
            result.append({
                "control_id": component.get("control_id"),
                "control_type": control_type,
                "text": component.get("text") or component.get("name") or "",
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


def _validate_decision(snapshot: dict, signature: str,
                       decision: GuiInteractionDecisionIn,
                       *, reason: str) -> None:
    expected = _snapshot_interactive_controls(snapshot)
    actual = decision.interaction_sequence
    if len(actual) != len(expected):
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_sequence_incomplete",
            "message": "Include every captured button, checkbox, and radio control in its original order.",
        })
    if decision.ui_signature != signature:
        raise HTTPException(status_code=409, detail={
            "code": "gui_interaction_signature_mismatch",
            "message": "This installer page has changed; review the latest capture.",
        })
    for index, (action, control) in enumerate(zip(actual, expected, strict=True), 1):
        if control["enabled"] is False and action.action != "none":
            raise HTTPException(status_code=422, detail={
                "code": "gui_interaction_disabled_control",
                "message": "Disabled installer controls cannot be selected for automation.",
            })
        if action.sequence != index or any(
            getattr(action, field) != control[field]
            for field in ("control_id", "control_type", "text", "current_state")
        ):
            raise HTTPException(status_code=422, detail={
                "code": "gui_interaction_control_mismatch",
                "message": "Control order or current state does not match the captured installer page.",
            })
    actionable = [item for item in actual if item.action != "none"]
    first_click = next(
        (index for index, item in enumerate(actionable)
         if item.control_type == "Button" and item.action == "click"),
        None,
    )
    if first_click is not None and first_click != len(actionable) - 1:
        raise HTTPException(status_code=422, detail={
            "code": "gui_interaction_after_transition",
            "message": "A button that may change the page must be the last selected action.",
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
        if len(sequence) != len(expected):
            return False
        parsed = [GuiInteractionAction.model_validate(item) for item in sequence]
        for index, (item, control) in enumerate(zip(parsed, expected, strict=True), 1):
            if control["enabled"] is False and item.action != "none":
                return False
            if item.sequence != index or any(
                getattr(item, field) != control[field]
                for field in ("control_id", "control_type", "text", "current_state")
            ):
                return False
        actionable = [item for item in parsed if item.action != "none"]
        first_click = next(
            (index for index, item in enumerate(actionable)
             if item.control_type == "Button" and item.action == "click"),
            None,
        )
        if first_click is not None:
            return (first_click == len(actionable) - 1
                    and action["expected_transition"] is True)
        return bool(actionable)
    except (TypeError, ValueError, KeyError):
        return False


def handle_observation(db: Session, device_id: UUID,
                       observation: GuiObservationIn) -> dict:
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == observation.job_id,
        SoftwareJob.device_id == device_id,
    ).with_for_update())
    if job is None or job.package_manager != "GUI" or job.action != "INSTALL":
        raise HTTPException(status_code=409, detail={
            "code": "gui_job_unavailable",
            "message": "This GUI installer job is not active.",
        })
    if job.status != "RUNNING":
        raise HTTPException(status_code=409, detail={
            "code": "gui_job_not_running",
            "message": "Human decisions are accepted only while the installer job is running.",
        })

    context = {
        "ui_signature": observation.ui_signature,
        "installer_identity": observation.installer_identity,
    }
    if observation.reason == "unfamiliar_ui":
        knowledge = db.scalar(select(GuiActionKnowledge).where(
            GuiActionKnowledge.fingerprint == observation.ui_signature,
        ).with_for_update())
        if knowledge is not None:
            valid_until = knowledge.valid_until
            if valid_until is not None and valid_until.tzinfo is None:
                valid_until = valid_until.replace(tzinfo=timezone.utc)
            saved_context = _read_json(knowledge.context_json)
            action = _read_json(knowledge.action_json)
            if (knowledge.validation_status == "VALID"
                    and (valid_until is None or valid_until > now_utc())
                    and saved_context == context
                    and _valid_cached_response(
                        observation.snapshot, observation.ui_signature, action)):
                knowledge.success_count += 1
                knowledge.last_used_at = now_utc()
                db.commit()
                return {
                    "kind": "CACHED",
                    "fingerprint": observation.ui_signature,
                    "interaction": action,
                }
            if knowledge.validation_status == "VALID":
                knowledge.validation_status = "INVALID"
                knowledge.failure_count += 1

    existing = db.scalar(select(GuiInteractionRequest).where(
        GuiInteractionRequest.job_id == observation.job_id,
        GuiInteractionRequest.session_id == str(observation.session_id),
        GuiInteractionRequest.capture_id == observation.capture_id,
    ).with_for_update())
    if existing is not None:
        if existing.fingerprint != observation.ui_signature:
            raise HTTPException(status_code=409, detail={
                "code": "gui_capture_conflict",
                "message": "This capture identifier was already used for a different page.",
            })
        if existing.status == "RESPONDED" and existing.decision_json:
            decision = _read_json(existing.decision_json)
            return {
                "kind": "DECISION",
                "request_id": str(existing.id),
                "interaction": decision,
            }
        return {"kind": "MANUAL", "request_id": str(existing.id)}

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
        fingerprint=observation.ui_signature,
        request_reason=observation.reason,
        installer_identity_json=json.dumps(
            observation.installer_identity, separators=(",", ":"), sort_keys=True),
        snapshot_json=json.dumps(
            observation.snapshot, separators=(",", ":"), ensure_ascii=True),
        status="PENDING",
        created_at=now,
        expires_at=expires_at,
    )
    db.add(request)
    db.commit()
    return {"kind": "MANUAL", "request_id": str(request.id)}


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
    row.decision_json = json.dumps(decision.model_dump(mode="json"),
                                   separators=(",", ":"), sort_keys=True)
    row.status = "RESPONDED"
    row.requested_by = admin_id
    row.answered_at = now
    db.commit()
    return row


def _save_validated_knowledge(db: Session, row: GuiInteractionRequest,
                              decision: dict) -> None:
    if decision.get("status") != "approved":
        return
    sequence = decision.get("interaction_sequence")
    if not isinstance(sequence, list) or not any(
            isinstance(item, dict) and item.get("action") != "none" for item in sequence):
        return
    fingerprint = row.fingerprint
    knowledge = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint,
    ).with_for_update())
    context = {
        "ui_signature": fingerprint,
        "installer_identity": _read_json(row.installer_identity_json),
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

    knowledge = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == result.fingerprint,
    ).with_for_update())
    expected_transition = None
    if request is not None:
        expected_transition = decision.get("expected_transition")
    elif knowledge is not None:
        expected_transition = _read_json(knowledge.action_json).get("expected_transition")
    if (expected_transition is not None
            and expected_transition != result.expected_transition):
        return {"accepted": False, "reason": "gui_transition_result_mismatch"}
    if (result.success and result.expected_transition
            and result.post_signature == result.fingerprint):
        return {"accepted": False, "reason": "gui_transition_not_observed"}
    if request is not None:
        request.result_json = json.dumps(result.model_dump(mode="json"), separators=(",", ":"))
        request.status = "VALIDATED" if result.success else "FAILED"
        request.validated_at = now_utc() if result.success else None
    if result.success:
        if request is not None:
            _save_validated_knowledge(db, request, decision)
        elif knowledge is not None:
            knowledge.success_count += 1
            knowledge.last_used_at = now_utc()
    elif knowledge is not None:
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


def pending_actions_for_device(db: Session, device_id: UUID) -> list[dict]:
    rows = db.scalars(select(GuiInteractionRequest).where(
        GuiInteractionRequest.device_id == device_id,
        GuiInteractionRequest.status == "RESPONDED",
        GuiInteractionRequest.expires_at > now_utc(),
    ).order_by(GuiInteractionRequest.answered_at)).all()
    result = []
    for row in rows:
        decision = _read_json(row.decision_json)
        if decision:
            result.append({
                "request_id": str(row.id),
                "job_id": str(row.job_id),
                "session_id": row.session_id,
                "capture_id": row.capture_id,
                "ui_signature": row.fingerprint,
                "decision": decision,
            })
    return result
