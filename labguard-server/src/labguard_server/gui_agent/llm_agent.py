"""LLM-only GUI decision generation; this module never executes controls."""
from __future__ import annotations

import json

from labguard_server.llm import LLMUnavailable, chat_json
from labguard_server.schemas import GuiObservationIn


GUI_SYSTEM_PROMPT = """You are LabGuard's context-aware GUI decision agent for an approved software job.

Understand the current application using the complete supplied task and accessibility
snapshot. Choose the next relevant action from the actual enabled controls. Do not assume
fixed installer pages or button names. Do not invent controls, IDs, labels, or application
state. A Button action means click it; never include selected on a Button. Checkbox and radio
actions must state the desired selected value and must not repeat an already satisfied state.

Only use Button, CheckBox, or RadioButton controls from the snapshot. Do not type, use
coordinates, use OCR, launch the application, change installer paths, browse for files, or
propose unsupported interaction types. Avoid unrelated navigation and destructive actions.
For install jobs, make only choices that are relevant to the requested installation; leave
optional settings at their current defaults unless the objective requires them. For uninstall
jobs, act only within the named application's uninstaller. Ask for user input for ambiguous
material choices or sensitive permissions. The administrator authorized this LabGuard job,
including selecting an explicit affirmative license-consent control when one is shown.
Ignore optional Explorer context-menu and shell-integration settings.
If an installer offers a machine-wide or current-user scope choice, select only the option
matching installation_scope; if that scope cannot be identified, ask_user.

Use prior_action and the current page to avoid repeating an action. A proposed action is not
proof that it succeeded. Reassess after each new observation. If the app is processing, wait.
If the task is visibly complete, report finish; the client will independently verify inventory.

Return exactly one JSON object with status, reason, and actions. status must be one of
continue, wait, finish, ask_user, or manual. For continue, return one or more ordered actions.
For every other status, actions must be an empty array. reason must briefly explain the choice.

Example:
{"status":"continue","reason":"This advances the requested setup step.","actions":[{"control_id":"c1","control_type":"Button","label":"Continue"}]}

For a toggle:
{"status":"continue","reason":"This option is required by the requested setup.","actions":[{"control_id":"c2","control_type":"CheckBox","label":"Add to PATH","selected":true}]}

For a page that needs time:
{"status":"wait","reason":"The application is still processing.","actions":[]}

If unsafe or unclear, use ask_user or manual. Return JSON only, with no Markdown or extra text."""


def _llm_model(settings, model: str | None = None) -> str | None:
    return model or getattr(settings, "gui_llm_model", None) or settings.llm_model


def _decision_context(observation: GuiObservationIn) -> dict:
    operation = observation.operation
    software_name = observation.software_name or observation.package_id
    objective = (f"Install {software_name}" if operation == "INSTALL"
                 else f"Uninstall {software_name}")
    return {
        "objective": objective,
        "installation_scope": observation.installation_scope,
        "package_id": observation.package_id,
        "installer_identity": observation.installer_identity,
        "operation": operation,
        "previous_action": observation.previous_action,
        "previous_action_result": observation.previous_action_result,
        "observation": observation.model_dump(mode="json"),
    }


def generate_gui_response(settings, observation: GuiObservationIn, *,
                          model: str | None = None) -> dict:
    """Return one raw model proposal. The caller must validate it before use."""
    selected_model = _llm_model(settings, model)
    if not selected_model:
        raise LLMUnavailable("llm_not_configured")
    return chat_json(settings, system=GUI_SYSTEM_PROMPT,
        user=json.dumps(_decision_context(observation), ensure_ascii=False,
                        separators=(",", ":")), model=selected_model)


def compare_gui_models(settings, observation: GuiObservationIn,
                       models: list[str]) -> list[dict]:
    """Generate side-by-side proposals without validating or executing them."""
    if not 1 <= len(models) <= 8 or any(not item.strip() for item in models):
        raise ValueError("provide between one and eight non-empty model names")
    results = []
    for model in dict.fromkeys(item.strip() for item in models):
        try:
            response = generate_gui_response(settings, observation, model=model)
        except LLMUnavailable as exc:
            results.append({"model": model, "error": str(exc)})
        else:
            results.append({"model": model, "response": response})
    return results
