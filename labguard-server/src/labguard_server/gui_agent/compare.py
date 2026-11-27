"""CLI for comparing GUI decision models; proposals are never executed.

Run from labguard-server with an installed project or PYTHONPATH=src:
python -m labguard_server.gui_agent.compare observation.json --models granite4:3b qwen3:4b
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from labguard_server.config import Settings
from labguard_server.gui_agent.llm_agent import compare_gui_models
from labguard_server.schemas import GuiObservationIn


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare GUI LLM proposals without clicking controls.")
    parser.add_argument("observation", type=Path, help="JSON file containing a GUI observation")
    parser.add_argument("--models", nargs="+", help="Models available through the configured LLM endpoint")
    args = parser.parse_args()

    server_root = Path(__file__).resolve().parents[3]
    load_dotenv(server_root / ".env")
    settings = Settings.from_env()
    try:
        raw_observation = json.loads(args.observation.read_text(encoding="utf-8"))
        observation = GuiObservationIn.model_validate(raw_observation)
        models = args.models or [settings.gui_llm_model or settings.llm_model]
        if not models or not models[0]:
            raise ValueError("set LLM_MODEL or provide --models")
        results = compare_gui_models(settings, observation, models)
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
