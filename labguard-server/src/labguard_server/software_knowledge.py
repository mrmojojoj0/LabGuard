"""Validated cache and server-side LLM interpretation for software requests."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.llm import LLMUnavailable, chat_json
from labguard_server.models import (Device, DevicePosition, Room, SoftwareCatalogPackage,
    SoftwareCommandKnowledge, TemporarySoftwareCommand, GuiActionKnowledge, now_utc)
from labguard_server.schemas import SoftwareCommandIntent
from labguard_server.schemas import GuiObservationIn

COMMAND_TTL = timedelta(hours=24)
COMMAND_PROMPT = """Interpret the administrator's request as software deployment intent.
Return only JSON with fields operation, software_name, target_devices, target_rooms,
version, installation_scope. operation is INSTALL or UNINSTALL. Targets are exact
names stated by the administrator; never invent a target. Do not return executable
paths, shell commands, package IDs, URLs, or additional fields. If any required fact
is missing, return empty targets so the server rejects the request. installation_scope
is MACHINE or USER. This output is a proposal and is revalidated by the server."""
GUI_PROMPT = """Choose one safe GUI action for the current approved installer/uninstaller page.
Return JSON fields kind, control_id, control_type, label, reason. kind is CLICK or MANUAL.
Only click an enabled Button whose label, after trimming whitespace, case and a trailing
wizard decoration such as > or ..., is appropriate to the operation. Return the exact
visible label and exact control_id from the observation:
for INSTALL use Next, Continue, Proceed, Install, Install now, Start installation,
Finish, Done, Complete, or an explicit affirmative license choice such as I Agree,
I Accept, Accept the License, or Agree to the Terms; for UNINSTALL use Next, Continue,
Proceed, Uninstall, Finish, Done, or Complete.
Never click rejection or decline choices, UAC/security, generic Yes/OK, Cancel, Back,
Repair, Restart, Reboot, Remove, or any other ambiguous/destructive control. If uncertain,
return kind MANUAL and null control_id/control_type/label. Never infer success from a click."""
SAFE_INSTALL_BUTTON_LABELS = {"next", "continue", "proceed", "install", "install now",
    "start installation", "finish", "done", "complete"}
SAFE_LICENSE_CONSENT_BUTTON_LABELS = {
    "i agree", "i accept", "accept license", "accept the license", "accept licence",
    "accept the licence", "accept terms", "accept the terms", "accept conditions",
    "accept the conditions", "accept agreement", "accept the agreement",
    "agree to license", "agree to the license", "agree to licence", "agree to the licence",
    "agree to terms", "agree to the terms", "agree to conditions", "agree to the conditions",
    "agree to agreement", "agree to the agreement", "i agree to the terms of service",
    "accept the terms of service",
}
SAFE_UNINSTALL_BUTTON_LABELS = {"next", "continue", "proceed", "uninstall", "finish", "done", "complete"}
GUI_ACTION_TTL = timedelta(days=180)


def _normalized_gui_button_label(value: str) -> str:
    label = re.sub(r"\s+", " ", value.replace("&", "")).strip().casefold()
    return re.sub(r"\s*(?:>+|\.{3}|…)\s*$", "", label).strip()


def normalize_command(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _resolve_targets(db: Session, intent: SoftwareCommandIntent) -> list[Device]:
    found: dict[UUID, Device] = {}
    for target in intent.target_devices:
        rows = db.scalars(select(Device).where(
            (Device.assigned_name.ilike(target)) | (Device.hostname.ilike(target)),
            Device.enabled.is_(True), Device.enrollment_state == "APPROVED")).all()
        exact = [row for row in rows if target.casefold() in {
            (row.assigned_name or "").casefold(), (row.hostname or "").casefold()}]
        if len(exact) != 1:
            raise HTTPException(status_code=422, detail={"code": "target_unresolved",
                "message": f"Device target '{target}' is missing or ambiguous."})
        found[exact[0].id] = exact[0]
    for target in intent.target_rooms:
        room = db.scalar(select(Room).where(Room.name.ilike(target), Room.archived_at.is_(None)))
        if room is None or room.name.casefold() != target.casefold():
            raise HTTPException(status_code=422, detail={"code": "target_unresolved",
                "message": f"Room target '{target}' is missing or ambiguous."})
        ids = db.scalars(select(DevicePosition.device_id).join(Device).where(
            DevicePosition.room_id == room.id, Device.enabled.is_(True),
            Device.enrollment_state == "APPROVED")).all()
        for device_id in ids:
            device = db.get(Device, device_id)
            if device:
                found[device.id] = device
    if not found:
        raise HTTPException(status_code=422, detail={"code": "no_targets",
            "message": "The request did not resolve to an approved, enabled device."})
    if len(found) > 50:
        raise HTTPException(status_code=422, detail={"code": "too_many_targets",
            "message": "A software request can target at most 50 devices."})
    return list(found.values())


def preview_software_command(db: Session, admin_id: UUID, settings, command: str,
                             live_inventory: dict | None = None) -> dict:
    normalized = normalize_command(command)
    if len(normalized) < 4:
        raise HTTPException(status_code=422, detail={"code": "invalid_command", "message": "Enter a complete software request."})
    knowledge = db.scalar(select(SoftwareCommandKnowledge).where(
        SoftwareCommandKnowledge.normalized_command == normalized,
        SoftwareCommandKnowledge.validation_status == "VALID"))
    reused = knowledge is not None and (knowledge.valid_until is None or knowledge.valid_until > now_utc())
    if reused:
        try:
            parsed = SoftwareCommandIntent.model_validate_json(knowledge.structured_command_json)
        except Exception:
            knowledge.validation_status = "INVALID"
            reused = False
    if not reused:
        try:
            raw = chat_json(settings, system=COMMAND_PROMPT, user=command)
            parsed = SoftwareCommandIntent.model_validate(raw)
        except LLMUnavailable as exc:
            code = str(exc)
            provider_status = code.removeprefix("llm_provider_http_")
            provider_messages = {
                "400": "Gemini rejected the request. Check that the configured model supports the OpenAI-compatible chat endpoint.",
                "401": "Gemini rejected the API key. Check LLM_API_KEY in the server .env file.",
                "403": "Gemini denied access. Check API enablement, key restrictions, and quota or billing access.",
                "404": "Gemini could not find the endpoint or model. Check LLM_BASE_URL and LLM_MODEL.",
                "429": "Gemini rate limit or quota was reached. Check Google AI Studio usage limits and retry later.",
            }
            if code == "llm_not_configured":
                message = "Configure LLM_BASE_URL and LLM_MODEL in the server .env file."
            elif code == "llm_provider_timeout":
                message = "Gemini did not respond before the configured timeout."
            elif code == "llm_provider_connection_failed":
                message = "The LabGuard server could not connect to Gemini. Check server network access."
            else:
                message = provider_messages.get(provider_status,
                    "Gemini could not interpret the request. Check its API status and server LLM configuration.")
            raise HTTPException(status_code=503, detail={"code": str(exc),
                "message": message + " You can also select software and targets manually."}) from exc
        except Exception as exc:
            raise HTTPException(status_code=422, detail={"code": "invalid_llm_command",
                "message": "The LLM response was incomplete or invalid; no job was created."}) from exc

    packages = db.scalars(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.approved.is_(True))).all()
    matched = [pkg for pkg in packages if parsed.software_name.casefold() in {
        pkg.display_name.casefold(), pkg.package_id.casefold()}]
    if len(matched) != 1:
        raise HTTPException(status_code=422, detail={"code": "software_unresolved",
            "message": "The request must identify exactly one approved software catalog entry."})
    package = matched[0]
    if parsed.installation_scope not in package.supported_scopes:
        raise HTTPException(status_code=422, detail={"code": "unsupported_scope",
            "message": "The approved package does not support the requested installation scope."})
    if package.version_policy == "PINNED" and parsed.version not in (None, package.approved_version):
        raise HTTPException(status_code=422, detail={"code": "version_not_approved",
            "message": "The requested version does not match the approved version."})
    if package.version_policy == "SELECTABLE" and not parsed.version:
        raise HTTPException(status_code=422, detail={"code": "version_required",
            "message": "This package requires a version to be selected."})
    targets = _resolve_targets(db, parsed)
    structured = {"operation": parsed.operation, "software_name": package.display_name,
        "catalog_package_id": str(package.id), "package_manager": package.package_manager,
        "package_id": package.package_id, "version": parsed.version or package.approved_version,
        "installation_scope": parsed.installation_scope,
        "target_device_ids": [str(row.id) for row in targets]}
    if parsed.operation == "UNINSTALL":
        inventory_ids = {}
        for device in targets:
            device_view = (live_inventory or {}).get(str(device.id), {})
            matches = [item for item in device_view.get("items", [])
                if item["name"].casefold() == package.display_name.casefold()
                and ((package.package_manager == "GUI" and item.get("source") == "WINDOWS_REGISTRY"
                      and (not package.publisher or (item.get("publisher") or "").casefold() == package.publisher.casefold()))
                     or (package.package_manager in {"WINGET", "CHOCO"}
                         and item.get("source") == package.package_manager
                         and item.get("package_id")))]
            if len(matches) != 1:
                raise HTTPException(status_code=409, detail={"code": "installation_unavailable",
                    "message": f"A unique supported inventory entry was not found on {device.assigned_name or device.hostname}."})
            inventory_ids[str(device.id)] = matches[0]["id"]
        structured["inventory_item_ids"] = inventory_ids
    if not reused:
        knowledge = SoftwareCommandKnowledge(id=uuid4(), normalized_command=normalized,
            original_command=command[:1000], operation=parsed.operation,
            structured_command_json=json.dumps(parsed.model_dump(mode="json"), separators=(",", ":")),
            catalog_package_id=package.id, validation_status="VALID")
        db.add(knowledge)
    else:
        knowledge.usage_count += 1
        knowledge.last_used_at = now_utc()
    temporary = TemporarySoftwareCommand(id=uuid4(), requested_by=admin_id,
        original_command=command[:1000], normalized_command=normalized,
        result_json=json.dumps(structured, separators=(",", ":")),
        expires_at=now_utc() + COMMAND_TTL)
    db.add(temporary)
    db.commit()
    return {"command_id": str(temporary.id), "reused": reused,
        "matched_package": package.display_name, "package_manager": package.package_manager,
        "operation": parsed.operation, "version": structured["version"],
        "installation_scope": parsed.installation_scope,
        "targets": [{"id": str(row.id), "name": row.assigned_name or row.hostname} for row in targets],
        "expires_at": temporary.expires_at.isoformat()}


def knowledge_stats(db: Session) -> dict:
    command_rows = db.scalars(select(SoftwareCommandKnowledge)).all()
    gui_rows = db.scalars(select(GuiActionKnowledge)).all()
    return {"command_entries": len(command_rows), "gui_action_entries": len(gui_rows),
        "command_llm_calls_avoided": sum(row.usage_count for row in command_rows),
        "gui_llm_calls_avoided": sum(row.success_count for row in gui_rows)}


def _gui_fingerprint(observation: GuiObservationIn) -> tuple[str, dict]:
    context = observation.model_dump(mode="json")
    context["window_title"] = re.sub(r"\s+", " ", context["window_title"]).strip().casefold()
    context["page_text"] = re.sub(r"\s+", " ", context["page_text"]).strip().casefold()
    context["installer_identity"] = context["installer_identity"].casefold().strip()
    context["package_id"] = context["package_id"].casefold().strip()
    context["controls"] = sorted(context["controls"], key=lambda item: item["control_id"])
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), context


def _validate_gui_action(raw: dict, observation: GuiObservationIn) -> dict | None:
    if raw.get("kind") == "MANUAL":
        return None
    if (raw.get("kind") != "CLICK" or not isinstance(raw.get("control_id"), str)
            or raw.get("control_type") != "Button" or not isinstance(raw.get("label"), str)):
        return None
    label = _normalized_gui_button_label(raw["label"])
    allowed = set(SAFE_INSTALL_BUTTON_LABELS)
    if observation.operation == "INSTALL":
        allowed.update(SAFE_LICENSE_CONSENT_BUTTON_LABELS)
    else:
        allowed = SAFE_UNINSTALL_BUTTON_LABELS
    if label not in allowed:
        return None
    controls = [item for item in observation.controls if item.control_id == raw["control_id"]]
    if len(controls) != 1:
        return None
    control = controls[0]
    actual_label = _normalized_gui_button_label(control.label)
    if control.control_type != "Button" or not control.enabled or actual_label != label:
        return None
    return {"kind": "CLICK", "control_id": control.control_id,
            "control_type": "Button", "label": control.label[:200]}


def decide_gui_action(db: Session, settings, observation: GuiObservationIn) -> dict:
    fingerprint, context = _gui_fingerprint(observation)
    cached = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint,
        GuiActionKnowledge.validation_status == "VALID"))
    if cached and (cached.valid_until is None or cached.valid_until > now_utc()):
        try:
            action = json.loads(cached.action_json)
        except (ValueError, TypeError):
            cached.validation_status = "INVALID"
            db.commit()
        else:
            validated = _validate_gui_action(action, observation)
            if validated:
                cached.last_used_at = now_utc()
                db.commit()
                return {"fingerprint": fingerprint, "action": validated, "reused": True}
            cached.validation_status = "INVALID"
            db.commit()
    try:
        raw = chat_json(settings, system=GUI_PROMPT,
            user=json.dumps(context, ensure_ascii=False, separators=(",", ":")))
    except LLMUnavailable as exc:
        logging.getLogger("labguard_server").warning("GUI LLM request failed: %s", str(exc)[:64])
        return {"fingerprint": fingerprint, "action": {"kind": "MANUAL",
            "reason": str(exc)[:64]}, "reused": False}
    logging.getLogger("labguard_server").info("GUI LLM response: %s",
        json.dumps(raw, ensure_ascii=False, separators=(",", ":"))[:2000])
    validated = _validate_gui_action(raw, observation)
    if validated is None:
        return {"fingerprint": fingerprint, "action": {"kind": "MANUAL",
            "reason": "unsupported_or_ambiguous_page"}, "reused": False}
    existing = db.scalar(select(GuiActionKnowledge).where(GuiActionKnowledge.fingerprint == fingerprint))
    if existing is None:
        db.add(GuiActionKnowledge(fingerprint=fingerprint,
            context_json=json.dumps(context, ensure_ascii=False, separators=(",", ":")),
            action_json=json.dumps(validated, separators=(",", ":")),
            validation_status="VALID", valid_until=now_utc() + GUI_ACTION_TTL))
    else:
        existing.context_json = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        existing.action_json = json.dumps(validated, separators=(",", ":"))
        existing.validation_status = "VALID"
        existing.valid_until = now_utc() + GUI_ACTION_TTL
        existing.failure_count = 0
    db.commit()
    return {"fingerprint": fingerprint, "action": validated, "reused": False}


def record_gui_action_result(db: Session, fingerprint: str, success: bool) -> bool:
    row = db.scalar(select(GuiActionKnowledge).where(GuiActionKnowledge.fingerprint == fingerprint))
    if row is None:
        return False
    if success:
        row.success_count += 1
        row.last_used_at = now_utc()
    else:
        row.failure_count += 1
        if row.failure_count >= 2:
            row.validation_status = "INVALID"
    db.commit()
    return True
