"""Persistence, job binding, and server integration for GUI decisions."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import select

from labguard_server.gui_agent.llm_agent import _llm_model, generate_gui_response
from labguard_server.gui_agent.policy import (
    GUI_ACTION_TTL,
    _gui_fingerprint,
    _is_license_review_page,
    _validate_gui_action,
    validate_model_decision,
)
from labguard_server.llm import LLMUnavailable
from labguard_server.models import (
    FileDelivery,
    FileUpload,
    GuiActionKnowledge,
    SoftwareCatalogPackage,
    SoftwareJob,
    now_utc,
)
from labguard_server.schemas import GuiActionResultIn, GuiObservationIn


def _client_action(decision: dict) -> dict:
    status = decision["status"]
    if status == "continue":
        return {"kind": "CLICK", "actions": decision["actions"]}
    kinds = {"wait": "WAIT", "finish": "FINISH", "ask_user": "ASK_USER", "manual": "MANUAL"}
    return {"kind": kinds[status], "reason": decision.get("reason", "")}


def decide_gui_action(db, settings, observation: GuiObservationIn) -> dict:
    model = _llm_model(settings)
    fingerprint, context = _gui_fingerprint(observation, model=model)
    license_review = _is_license_review_page(observation)
    cached = None if license_review else db.scalar(select(GuiActionKnowledge).where(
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
                decision = {"status": "continue", "reason": "validated_cached_action",
                            "actions": validated["actions"]}
                return {"fingerprint": fingerprint, "action": _client_action(decision),
                        "status": decision["status"], "reused": True}
            cached.validation_status = "INVALID"
            db.commit()

    try:
        raw = generate_gui_response(settings, observation, model=model)
    except LLMUnavailable as exc:
        logging.getLogger("labguard_server.gui_agent").warning(
            "GUI LLM request failed model=%s error=%s", model, str(exc)[:64])
        decision = {"status": "manual", "reason": str(exc)[:120], "actions": []}
    except Exception:
        logging.getLogger("labguard_server.gui_agent").exception(
            "Unexpected GUI LLM decision error")
        decision = {"status": "manual", "reason": "llm_decision_error", "actions": []}
    else:
        logging.getLogger("labguard_server.gui_agent").info(
            "GUI model response model=%s response=%s", model,
            json.dumps(raw, ensure_ascii=False, separators=(",", ":"))[:2000])
        decision = validate_model_decision(raw, observation)

    if decision["status"] == "continue":
        action = _client_action(decision)
        if not license_review:
            valid_until = now_utc() + GUI_ACTION_TTL
            existing = db.scalar(select(GuiActionKnowledge).where(
                GuiActionKnowledge.fingerprint == fingerprint))
            if existing is None:
                db.add(GuiActionKnowledge(fingerprint=fingerprint,
                    context_json=json.dumps(context, ensure_ascii=False,
                                            separators=(",", ":")),
                    action_json=json.dumps(action, separators=(",", ":")),
                    validation_status="VALID", valid_until=valid_until))
            else:
                existing.context_json = json.dumps(context, ensure_ascii=False,
                                                   separators=(",", ":"))
                existing.action_json = json.dumps(action, separators=(",", ":"))
                existing.validation_status = "VALID"
                existing.valid_until = valid_until
                existing.failure_count = 0
            db.commit()
    else:
        action = _client_action(decision)
    return {"fingerprint": fingerprint, "action": action,
            "status": decision["status"], "reused": False}


def record_gui_action_result(db, fingerprint: str, success: bool) -> bool:
    row = db.scalar(select(GuiActionKnowledge).where(
        GuiActionKnowledge.fingerprint == fingerprint))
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


def decide_gui_action_for_job(factory, device_id, settings,
                              observation: GuiObservationIn) -> dict | None:
    with factory() as db:
        job = db.get(SoftwareJob, observation.job_id)
        if (job is None or job.device_id != device_id or job.status != "RUNNING"
                or job.package_manager != "GUI"):
            return None
        if observation.operation != job.action or observation.package_id != job.package_id:
            return None
        if job.action == "INSTALL":
            delivery = db.scalar(select(FileDelivery).where(
                FileDelivery.software_job_id == job.id))
            upload = db.get(FileUpload, delivery.file_upload_id) if delivery else None
            if upload is None or observation.installer_identity != upload.original_filename:
                return None
            package = db.get(SoftwareCatalogPackage, job.catalog_package_id) if job.catalog_package_id else None
            software_name = package.display_name if package else Path(upload.original_filename).stem
        elif job.action == "UNINSTALL":
            package = db.get(SoftwareCatalogPackage, job.catalog_package_id) if job.catalog_package_id else None
            target = json.loads(job.gui_target_json) if job.gui_target_json else None
            if target is None or observation.installer_identity != target.get("name"):
                return None
            if package is not None and (not package.approved
                    or package.package_manager != "GUI"
                    or observation.installer_identity.casefold() != package.display_name.casefold()):
                return None
            software_name = package.display_name if package else target["name"]
        observation = observation.model_copy(update={
            "software_name": software_name,
            "installation_scope": job.installation_scope,
        })
        return decide_gui_action(db, settings, observation)


def record_gui_action_result_for_job(factory, device_id,
                                     result: GuiActionResultIn) -> bool:
    with factory() as db:
        job = db.get(SoftwareJob, result.job_id)
        if (job is None or job.device_id != device_id or job.status != "RUNNING"
                or job.package_manager != "GUI"):
            return False
        return record_gui_action_result(db, result.fingerprint,
            success=result.success and result.expected_transition)
