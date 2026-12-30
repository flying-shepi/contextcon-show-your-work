# HackerEarth submission fields — ContextCon (prepared, not yet submitted)

Deadline: 2027-01-17 09:30 Pacific / 13:30 America/Port_of_Spain.
Checklist (official page): recorded demo under 5 minutes; public GitHub
repository with setup instructions; documentation optional.

## Project title
Show Your Work — auditable multi-agent memory on Meko

## Tagline
Every claim carries its evidence, its author, and its verdict.

## Theme
Auditability

## Description
Multi-agent systems produce decisions fast and explain them badly: the
reasoning ends up scattered across chat logs, truncated context, and
handoffs nobody can reconstruct. Show Your Work runs a small agent org
against one shared Meko datapack, so every goal, claim, challenge, and
verdict is written to Meko with an actor, a timestamp, and a stated
reason, and can be retrieved later by any role — including an auditor
using the same retrieval surface as everyone else.

The three-act demo runs live against Meko Cloud. Act 1: an unsupported
numeric claim ("revenue grew 47%") is blocked by the auditor, then
approved when resubmitted with evidence; claim, block, resubmission,
and approval form a parent-linked trace chain in the datapack. Act 2:
a lesson (EXP-001) stored in Meko memory makes repeated unsupported
claims escalate notice -> warn -> systemic. Act 3: the approval chain
is replayed and an audit report covering 10 decision traces is stored
back into Meko as an artifact. A fresh client with no local state then
searches the datapack and finds the evidence and the lesson, proving
the record survives the session.

Python standard library only; 20 unit tests. Without an API key the
demo falls back to a clearly labelled local mock.

## How Meko is used (context layer)
- Datapack `show-your-work` is the single shared context store.
- Decision traces: MCP `conversation_create` + `conversation_add_message`
  (structured JSON payload per trace, parent-linked).
- Memory: `memory_add` / `memory_search` for evidence and lessons.
- Retrieval: `context_search` for the auditor's replay/metrics step.
- Artifacts: `artifact_put` stores `audit-report.json` in the datapack.
- REST is used to find/create the datapack (`ensure_datapack`).
- Verified live 2026-12-30; sanitized log in
  `docs/evidence/meko-cloud-run.log`.

## Tech stack
Python 3.11+ (stdlib only), Meko Cloud MCP + REST.

## Links
- Repository: https://github.com/flying-shepi/contextcon-show-your-work
- Demo video: TO UPLOAD (file ready locally, needs public link)
- Documentation: README.md + docs/demo-script.md in the repository

## Setup (summary)
1. Python 3.11+, no packages to install.
2. `export MEKO_API_KEY=<redacted>` (cloud.mekodata.ai > Settings > API Keys)
3. `python3 -m src.demo --mode mcp` (or omit the key for labelled mock)
4. Tests: `python3 -m unittest discover -s tests -v`

## Metrics note
Token figures in the demo are an illustrative heuristic
(naive 72,000 assumed; shared = len(context_search)//4 + 800),
not billing data.
