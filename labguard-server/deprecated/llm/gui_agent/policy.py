"""Safety policy for context-aware GUI decisions."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import timedelta

from labguard_server.schemas import GuiControlObservation, GuiObservationIn

SAFE_LICENSE_CONSENT_LABELS = {
    "accept", "agree", "i agree", "i accept", "accept license", "accept the license", "accept licence",
    "accept the licence", "accept terms", "accept the terms", "accept conditions",
    "accept the conditions", "accept agreement", "accept the agreement",
    "i accept license", "i accept the license", "i accept licence", "i accept the licence",
    "i accept terms", "i accept the terms", "i accept conditions", "i accept the conditions",
    "i accept agreement", "i accept the agreement",
    "agree to license", "agree to the license", "agree to licence", "agree to the licence",
    "agree to terms", "agree to the terms", "agree to conditions", "agree to the conditions",
    "agree to agreement", "agree to the agreement", "i agree to the terms of service",
    "i agree to license", "i agree to the license", "i agree to licence", "i agree to the licence",
    "i agree to terms", "i agree to the terms", "i agree to conditions", "i agree to the conditions",
    "i agree to agreement", "i agree to the agreement",
    "accept the terms of service", "i agree to the license agreement",
}


INSTALL_IGNORED_BUTTON_LABELS = {"browse"}
LICENSE_IGNORED_NAVIGATION_LABELS = {"back", "< back", "cancel", "close"}
GUI_ACTION_TTL = timedelta(days=180)
INSTALL_OPTION_NEGATIVE = re.compile(
    r"\b(?:do not|don't|dont|cannot|can't|won't|will not|never|without)\b.{0,80}\b(?:add|create|register|desktop|path|environment|shortcut|icon)\b"
    r"|\bno\s+(?:desktop|path|shortcut|icon)\b",
    re.I,
)
SENSITIVE_TOGGLE = re.compile(
    r"\b(?:security|firewall|antivirus|defender|protection|telemetry|diagnostic|"
    r"data collection|usage data|privacy|send|share|upload|driver|certificate|"
    r"credential|password|administrator|admin privileges|all users|everyone|"
    r"current user|per-user|install for (?:the )?user|"
    r"system[- ]wide|machine[- ]wide|user data|personal|profile|settings|"
    r"configuration|context menu|shell extension|explorer integration|right-click|"
    r"delete|erase|wipe|format|clear data|remove data|remove files|"
    r"uninstall|reboot|restart)\b", re.I,
)
MACHINE_SCOPE_CHOICE = re.compile(
    r"\b(?:all users|for all users|for everyone|anyone who uses this computer|"
    r"machine[- ]wide|system[- ]wide|"
    r"install(?:ation)? for (?:the )?machine|for this computer|entire computer)\b", re.I)
USER_SCOPE_CHOICE = re.compile(
    r"\b(?:current user|just me|only me|only for me|per-user|"
    r"install(?:ation)? for (?:the )?user|"
    r"for this user)\b", re.I)
INSTALL_SCOPE_HINT = re.compile(
    r"\b(?:all users|for everyone|anyone who uses this computer|machine[- ]wide|"
    r"system[- ]wide|current user|just me|only me|only for me|per-user|"
    r"for this computer|install(?:ation)? for (?:the )?(?:user|machine))\b", re.I)
INSTALL_SCOPE_PAGE_CONTEXT = re.compile(
    r"\b(?:install(?:ation)?\s+(?:scope|type)|scope of (?:the )?installation|"
    r"choose where to install|choose who (?:can|should) use)\b|"
    r"\bwhere should .{1,60} be installed\b", re.I)
LICENSE_CHOICE = re.compile(
    r"\b(?:i\s+(?:accept|agree)|accept\s+(?:the\s+)?(?:license|licence|terms|conditions|agreement)|"
    r"agree\s+to\s+(?:the\s+)?(?:license|licence|terms|conditions|agreement)|"
    r"(?:i\s+)?do\s+not\s+(?:accept|agree)|(?:i\s+)?(?:reject|decline|disagree))\b",
    re.I,
)
LICENSE_REJECTION = re.compile(
    r"\b(?:do\s+not\s+accept|do\s+not\s+agree|reject|decline|disagree)\b", re.I,
)
LICENSE_PAGE_HINT = re.compile(
    r"\b(?:license|licence)\s+agreement\b|\bterms\s+(?:of\s+service|and\s+conditions)\b",
    re.I,
)
LICENSE_ACCEPTANCE = re.compile(
    r"\b(?:accept|agree)\b.*\b(?:license|licence|terms?|agreement|conditions?|eula)\b|"
    r"\b(?:license|licence|terms?|agreement|conditions?|eula)\b.*\b(?:accept|agree)\b",
    re.I,
)
COMMON_BLOCKED_BUTTON = re.compile(
    r"\b(?:cancel|back|close|exit|quit|restart|reboot|repair|yes|no|ok|okay|"
    r"decline|reject|deny|not now)\b", re.I)
INSTALL_BLOCKED_BUTTON = re.compile(
    r"\b(?:uninstall|remove|delete|launch|run|open|browse|format|wipe|"
    r"change (?:the )?(?:install|installation) (?:directory|folder|location)|"
    r"select (?:a )?(?:directory|folder|location))\b", re.I)
UNINSTALL_BLOCKED_BUTTON = re.compile(
    r"\b(?:install|launch|run|open|browse|format|wipe|erase|delete|repair|modify|"
    r"reinstall|clear|reset|remove (?:personal|user|profile|account|settings|"
    r"configuration|files|folders|directories|data|everything|all|leftovers))\b", re.I)
SENSITIVE_CONFIRMATION_CONTEXT = re.compile(
    r"\b(?:overwrite|replace|delete|erase|clear|format)\b.{0,100}\b(?:existing|"
    r"files?|data|settings|profile|directory|folder)\b|"
    r"\b(?:target|destination)\s+(?:directory|folder)\b.{0,100}\b(?:already exists|"
    r"exist|overwrite|replace)\b",
    re.I,
)
SENSITIVE_BUTTON = re.compile(
    r"\b(?:allow|grant|trust|permission|security|privacy|telemetry|driver|firewall|"
    r"credential|password|certificate|disable protection)\b", re.I)
CONSENT_VERB = re.compile(r"\b(?:accept|agree)\b", re.I)


def _normalized_gui_button_label(value: str) -> str:
    label = re.sub(r"\s+", " ", value.replace("&", "")).strip().casefold()
    return re.sub(r"\s*(?:>+|\.{3}|…)\s*$", "", label).strip()


def _is_affirmative_license_label(label: str) -> bool:
    normalized = _normalized_gui_button_label(label)
    return (normalized in SAFE_LICENSE_CONSENT_LABELS
            or (not LICENSE_REJECTION.search(normalized)
                and bool(LICENSE_ACCEPTANCE.search(normalized))))


def _is_license_review_page(observation: GuiObservationIn) -> bool:
    if observation.operation != "INSTALL":
        return False
    if LICENSE_PAGE_HINT.search(f"{observation.window_title} {observation.page_text}"):
        return True
    for control in observation.controls:
        if control.control_type not in {"Button", "CheckBox", "RadioButton"}:
            continue
        if LICENSE_CHOICE.search(control.label) or LICENSE_ACCEPTANCE.search(control.label):
            return True
        if control.control_type in {"CheckBox", "RadioButton"} and re.search(
                r"\b(?:license|licence|terms|agreement|conditions)\b", control.label, re.I):
            return True
    return False


def _license_consent_action_required(observation: GuiObservationIn) -> bool:
    if not _is_license_review_page(observation):
        return False
    if _is_affirmative_license_label(observation.previous_action or ""):
        return False
    affirmative = [control for control in observation.controls
        if control.control_type in {"Button", "CheckBox", "RadioButton"}
        and not LICENSE_REJECTION.search(control.label)
        and _is_affirmative_license_label(control.label)]
    if any(control.control_type in {"CheckBox", "RadioButton"}
           and control.selected is True for control in affirmative):
        return False
    return True


def _is_affirmative_license_consent(control: GuiControlObservation,
                                    observation: GuiObservationIn) -> bool:
    return (
        control.control_type in {"CheckBox", "RadioButton"}
        and _is_affirmative_license_label(control.label)
        and _is_license_review_page(observation)
    )


def _safe_button_action(control: GuiControlObservation,
                        observation: GuiObservationIn) -> bool:
    if not control.enabled or control.control_type != "Button":
        return False
    label = _normalized_gui_button_label(control.label)
    if not label or LICENSE_REJECTION.search(label) or COMMON_BLOCKED_BUTTON.search(label):
        return False
    if SENSITIVE_CONFIRMATION_CONTEXT.search(
            f"{observation.window_title} {observation.page_text}"):
        return False
    if SENSITIVE_BUTTON.search(label):
        return False
    if CONSENT_VERB.search(label):
        return (_is_license_review_page(observation)
                and _is_affirmative_license_label(label))
    if observation.operation == "INSTALL":
        return not INSTALL_BLOCKED_BUTTON.search(label)
    return not UNINSTALL_BLOCKED_BUTTON.search(label)


def _safe_toggle_action(control: GuiControlObservation,
                        observation: GuiObservationIn) -> bool:
    """Allow contextual low-risk selections; require clarification for sensitive choices."""
    if not control.enabled or control.control_type not in {"CheckBox", "RadioButton"}:
        return False
    if LICENSE_REJECTION.search(control.label):
        return False
    if _is_affirmative_license_consent(control, observation):
        return True
    if CONSENT_VERB.search(control.label):
        return False
    if LICENSE_CHOICE.search(control.label):
        return False
    if INSTALL_OPTION_NEGATIVE.search(control.label):
        return False
    if observation.operation == "INSTALL" and INSTALL_SCOPE_HINT.search(control.label):
        return _install_scope_kind(control.label, observation) == observation.installation_scope
    if SENSITIVE_TOGGLE.search(control.label):
        return False
    if SENSITIVE_CONFIRMATION_CONTEXT.search(
            f"{observation.window_title} {observation.page_text}"):
        return False
    return True


def _install_scope_kind(label: str, observation: GuiObservationIn) -> str | None:
    if not INSTALL_SCOPE_HINT.search(label):
        return None
    page_context = f"{observation.window_title} {observation.page_text}"
    explicit_label_context = re.search(
        r"\binstall(?:ation)?\s+for\b|\b(?:machine|system)[- ]wide\b|"
        r"\bper-user\b|\b(?:for all users|for everyone|for this computer|"
        r"current user|just me|only me|only for me)\b",
        label, re.I)
    if not explicit_label_context and not INSTALL_SCOPE_PAGE_CONTEXT.search(page_context):
        return None
    if MACHINE_SCOPE_CHOICE.search(label):
        return "MACHINE"
    if USER_SCOPE_CHOICE.search(label):
        return "USER"
    return None


def _install_scope_actions_valid(actions: list[dict],
                                 observation: GuiObservationIn) -> bool:
    if observation.operation != "INSTALL" or observation.installation_scope not in {"MACHINE", "USER"}:
        return True
    scope_controls = [control for control in observation.controls
        if control.control_type in {"Button", "CheckBox", "RadioButton"}
        and _install_scope_kind(control.label, observation) is not None]
    if not scope_controls:
        return True
    expected_ids = {control.control_id for control in scope_controls
                    if _install_scope_kind(control.label, observation)
                    == observation.installation_scope}
    if not expected_ids:
        return False
    controls_by_id = {control.control_id: control for control in scope_controls}
    chosen_expected = any(
        action.get("control_id") in expected_ids
        and ((controls_by_id[action["control_id"]].control_type == "Button"
              and action.get("control_type") == "Button")
             or (controls_by_id[action["control_id"]].control_type in {"CheckBox", "RadioButton"}
                 and action.get("selected") is True))
        for action in actions)
    previously_confirmed = (
        observation.previous_action_result in {"selection_confirmed", "transitioned"}
        and _install_scope_kind(observation.previous_action or "", observation)
        == observation.installation_scope)
    expected_already_selected = any(control.control_id in expected_ids
                                    and control.control_type in {"CheckBox", "RadioButton"}
                                    and control.selected is True for control in scope_controls)
    conflicting = [control for control in scope_controls
                   if control.control_type in {"CheckBox", "RadioButton"}
                   and control.control_id not in expected_ids and control.selected is True]
    if conflicting:
        if any(control.control_type == "CheckBox" for control in conflicting):
            return False
        expected_radio_action = any(action.get("control_id") in expected_ids
            and action.get("control_type") == "RadioButton"
            and action.get("selected") is True for action in actions)
        if not expected_radio_action:
            return False
    navigation_requested = any(action.get("control_type") == "Button" for action in actions)
    if (navigation_requested and not (chosen_expected or expected_already_selected
                                      or previously_confirmed)):
        return False
    return True


def _gui_fingerprint(observation: GuiObservationIn,
                     model: str | None = None) -> tuple[str, dict]:
    context = observation.model_dump(mode="json")
    context["window_title"] = re.sub(r"\s+", " ", context["window_title"]).strip().casefold()
    context["page_text"] = re.sub(r"\s+", " ", context["page_text"]).strip().casefold()
    context["installer_identity"] = context["installer_identity"].casefold().strip()
    context["package_id"] = context["package_id"].casefold().strip()
    if model:
        context["decision_model"] = model.casefold().strip()
    for control in context["controls"]:
        control["label"] = control["label"].replace("&", "")
    context["controls"] = sorted(context["controls"], key=lambda item: item["control_id"])
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), context


def _validate_gui_action(raw: dict, observation: GuiObservationIn) -> dict | None:
    if raw.get("kind") == "MANUAL":
        return None
    if raw.get("kind") != "CLICK":
        return None
    raw_actions = raw.get("actions")
    if raw_actions is None and isinstance(raw.get("control_id"), str):
        raw_actions = [raw]
    if not isinstance(raw_actions, list) or not 1 <= len(raw_actions) <= 8:
        return None
    observed_ids = {item.control_id for item in observation.controls}
    canonical_actions = []
    for action in raw_actions:
        if not isinstance(action, dict):
            return None
        control_id = action.get("control_id")
        if isinstance(control_id, str) and control_id in observed_ids:
            canonical_actions.append(action)
            continue
        # Small models sometimes put the control's label in control_id (for
        # example "Next"). Accept that only when its exact type and normalized
        # label identify one enabled observed control. All safety checks below
        # still run against the canonical observation entry.
        control_type = action.get("control_type")
        raw_label = action.get("label")
        if not isinstance(control_type, str) or not isinstance(raw_label, str):
            return None
        matches = [item for item in observation.controls
            if item.enabled and item.control_type == control_type
            and _normalized_gui_button_label(item.label)
            == _normalized_gui_button_label(raw_label)]
        if len(matches) != 1:
            return None
        canonical_action = dict(action)
        canonical_action["control_id"] = matches[0].control_id
        canonical_actions.append(canonical_action)
    raw_actions = canonical_actions
    non_actionable = [action for action in raw_actions
                      if isinstance(action, dict)
                      and action.get("control_type") in {"Text", "Hyperlink"}]
    if non_actionable:
        actionable_actions = [action for action in raw_actions
                              if not (isinstance(action, dict)
                                      and action.get("control_type") in {"Text", "Hyperlink"})]
        if actionable_actions:
            raw_actions = actionable_actions
            logging.getLogger("labguard_server").warning(
                "Dropped Text/Hyperlink entries from GUI action sequence; these are not clickable")
    if observation.operation == "INSTALL":
        controls_by_id = {item.control_id: item for item in observation.controls}

        def is_safe_forward_button(action: dict) -> bool:
            if not isinstance(action, dict) or action.get("control_type") != "Button":
                return False
            control = controls_by_id.get(action.get("control_id"))
            if (control is None or not control.enabled or control.control_type != "Button"
                    or _normalized_gui_button_label(str(action.get("label", "")))
                    != _normalized_gui_button_label(control.label)):
                return False
            return _safe_button_action(control, observation)

        forward_button_requested = any(is_safe_forward_button(action)
                                       for action in raw_actions)
        seen_forward_labels = set()
        deduplicated_actions = []
        duplicate_forward_button = False
        for action in raw_actions:
            if is_safe_forward_button(action):
                control = controls_by_id[action["control_id"]]
                label = _normalized_gui_button_label(control.label)
                if label in seen_forward_labels:
                    duplicate_forward_button = True
                    continue
                seen_forward_labels.add(label)
            deduplicated_actions.append(action)
        if duplicate_forward_button:
            raw_actions = deduplicated_actions
            logging.getLogger("labguard_server").warning(
                "Dropped duplicate forward-button actions with the same label")
        browse_ids = {
            action.get("control_id") for action in raw_actions
            if isinstance(action, dict)
            and action.get("control_type") == "Button"
            and _normalized_gui_button_label(str(action.get("label", "")))
            in INSTALL_IGNORED_BUTTON_LABELS
        }
        if forward_button_requested and browse_ids:
            raw_actions = [action for action in raw_actions
                           if not (isinstance(action, dict)
                                   and action.get("control_id") in browse_ids)]
            logging.getLogger("labguard_server").warning(
                "Dropped Browse from GUI action sequence; installation uses the default directory")
        if forward_button_requested:
            filtered_actions = []
            for action in raw_actions:
                if (isinstance(action, dict)
                        and action.get("control_type") in {"CheckBox", "RadioButton"}):
                    control = controls_by_id.get(action.get("control_id"))
                    if (control is not None
                            and control.control_type == action.get("control_type")
                            and _normalized_gui_button_label(str(action.get("label", "")))
                            == _normalized_gui_button_label(control.label)):
                        affirmative_consent = _is_affirmative_license_consent(control, observation)
                        state_allows_change = (control.selected is False
                            if control.control_type == "CheckBox"
                            else control.selected is not True)
                        requested_change = action.get("selected") is True
                        if (not affirmative_consent
                                and (not _safe_toggle_action(control, observation)
                                     or not state_allows_change or not requested_change)):
                            logging.getLogger("labguard_server").info(
                                "Dropped unsupported or unsafe installer toggle control=%s label=%s",
                                control.control_id, control.label[:120])
                            continue
                filtered_actions.append(action)
            raw_actions = filtered_actions
    if _is_license_review_page(observation) and len(raw_actions) > 1:
        controls_by_id = {item.control_id: item for item in observation.controls}

        def is_requested_consent(action: dict) -> bool:
            control = controls_by_id.get(action.get("control_id"))
            if (control is None or not control.enabled
                    or control.control_type != action.get("control_type")
                    or _normalized_gui_button_label(control.label)
                    != _normalized_gui_button_label(str(action.get("label", "")))
                    or LICENSE_REJECTION.search(control.label)):
                return False
            label = _normalized_gui_button_label(control.label)
            if control.control_type == "Button":
                return _is_affirmative_license_label(label)
            return (control.control_type in {"CheckBox", "RadioButton"}
                    and action.get("selected") is True
                    and _is_affirmative_license_consent(control, observation))

        consent_requested = any(
            isinstance(action, dict) and is_requested_consent(action)
            for action in raw_actions)
        ignored_navigation = {
            action.get("control_id") for action in raw_actions
            if isinstance(action, dict)
            and action.get("control_type") == "Button"
            and _normalized_gui_button_label(str(action.get("label", "")))
            in LICENSE_IGNORED_NAVIGATION_LABELS
        }
        if consent_requested and ignored_navigation:
            raw_actions = [action for action in raw_actions
                           if not (isinstance(action, dict)
                                   and action.get("control_id") in ignored_navigation)]
            logging.getLogger("labguard_server").warning(
                "Dropped Back/Cancel/Close buttons from license consent action sequence")
    if _is_license_review_page(observation) and len(raw_actions) > 1:
        last_action = raw_actions[-1]
        if isinstance(last_action, dict) and isinstance(last_action.get("control_id"), str):
            last_controls = [item for item in observation.controls
                if item.control_id == last_action["control_id"]]
            if len(last_controls) == 1:
                last_control = last_controls[0]
                last_label = last_action.get("label")
                affirmative_radio_requested = any(
                    isinstance(item, dict)
                    and item.get("control_type") == "RadioButton"
                    and item.get("selected") is not False
                    and not LICENSE_REJECTION.search(str(item.get("label", "")))
                    and _is_affirmative_license_label(str(item.get("label", "")))
                    for item in raw_actions[:-1])
                if (last_action.get("control_type") == "Button"
                        and last_control.control_type == "Button" and not last_control.enabled
                        and isinstance(last_label, str)
                        and _normalized_gui_button_label(last_label)
                        == _normalized_gui_button_label(last_control.label)
                        and _normalized_gui_button_label(last_control.label)
                        in {"next", "continue", "proceed"}
                        and affirmative_radio_requested):
                    logging.getLogger("labguard_server").info(
                        "Deferring disabled %s until after affirmative license consent",
                        last_control.label)
                    raw_actions = raw_actions[:-1]
    validated_actions = []
    seen_ids = set()
    button_seen = False
    for action_index, action in enumerate(raw_actions):
        if not isinstance(action, dict) or not isinstance(action.get("control_id"), str):
            return None
        control_id = action["control_id"]
        if control_id in seen_ids:
            return None
        seen_ids.add(control_id)
        controls = [item for item in observation.controls if item.control_id == control_id]
        if len(controls) != 1:
            return None
        control = controls[0]
        control_type = action.get("control_type")
        raw_label = action.get("label")
        if (control.control_type != control_type or not control.enabled
                or not isinstance(raw_label, str)
                or _normalized_gui_button_label(raw_label)
                != _normalized_gui_button_label(control.label)):
            return None
        if LICENSE_REJECTION.search(control.label):
            return None
        if control.control_type == "Button":
            if button_seen or action_index != len(raw_actions) - 1:
                return None
            button_seen = True
            if not _safe_button_action(control, observation):
                return None
            validated_actions.append({"control_id": control.control_id,
                "control_type": "Button", "label": control.label.replace("&", "")[:200]})
        elif control.control_type in {"CheckBox", "RadioButton"}:
            selection_requested = action.get("selected") is True
            state_allows_change = (control.selected is False
                if control.control_type == "CheckBox"
                else control.selected is not True)
            if (not selection_requested or not state_allows_change
                    or not _safe_toggle_action(control, observation)):
                return None
            validated_actions.append({"control_id": control.control_id,
                "control_type": control.control_type,
                "label": control.label.replace("&", "")[:200],
                "selected": True})
        else:
            return None
    if not _install_scope_actions_valid(validated_actions, observation):
        return None
    if (_license_consent_action_required(observation)
            and not any(item["control_type"] in {"Button", "CheckBox", "RadioButton"}
                        and _is_affirmative_license_label(item["label"])
                        for item in validated_actions)):
        return None
    return {"kind": "CLICK", "actions": validated_actions}


DECISION_STATUSES = {"continue", "wait", "finish", "ask_user", "manual"}


def normalize_model_decision(raw: dict) -> dict:
    """Normalize current status output and older Granite kind output."""
    if not isinstance(raw, dict):
        return {"status": "manual", "reason": "invalid_model_response", "actions": []}
    status = raw.get("status")
    actions = raw.get("actions")
    if status is None and raw.get("kind") == "CLICK":
        status, actions = "continue", raw.get("actions")
        if actions is None and isinstance(raw.get("control_id"), str):
            actions = [raw]
    elif status is None and raw.get("kind") == "MANUAL":
        status, actions = "manual", []
    if not isinstance(status, str) or status not in DECISION_STATUSES:
        return {"status": "manual", "reason": "invalid_model_status", "actions": []}
    reason = raw.get("reason", "")
    if not isinstance(reason, str):
        reason = ""
    reason = re.sub(r"\s+", " ", reason).strip()[:300]
    if status == "continue":
        if not isinstance(actions, list) or not actions:
            return {"status": "manual", "reason": "continue_without_actions", "actions": []}
        return {"status": status, "reason": reason, "actions": actions}
    if actions not in (None, []):
        return {"status": "manual", "reason": "non_continue_with_actions", "actions": []}
    return {"status": status, "reason": reason, "actions": []}


def validate_model_decision(raw: dict, observation: GuiObservationIn) -> dict:
    decision = normalize_model_decision(raw)
    if decision["status"] != "continue":
        return decision
    validated = _validate_gui_action({"kind": "CLICK", "actions": decision["actions"]}, observation)
    if validated is None:
        return {"status": "manual", "reason": "action_failed_policy_validation", "actions": []}
    return {**decision, "actions": validated["actions"]}


