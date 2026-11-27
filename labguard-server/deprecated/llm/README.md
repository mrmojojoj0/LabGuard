# Deprecated LLM assistance

The server no longer imports or runs these modules. They are archived for future
reference while LLM-assisted software commands and GUI installer automation are
disabled.

- `llm.py` contains the former provider client.
- `software_knowledge.py` contains the former natural-language command parser and
  GUI knowledge wrappers.
- `gui_agent/` contains the former GUI prompt, proposal generation, policy, job
  binding, and model comparison tool.

GUI install and uninstall jobs are rejected by the active server and client. The
archived modules are not part of the installed `labguard_server` package and cannot
be started with `python -m` from this directory.

The command request schemas live here as well. ORM declarations for the historical
LLM knowledge tables remain in the active models module so existing database tables
and data are preserved; no active service reads or writes those records.
