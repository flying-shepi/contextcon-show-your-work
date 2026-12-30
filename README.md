# Show Your Work — auditable multi-agent memory on Meko

**ContextCon Hackathon · Theme 07 — Auditability**

A six-role agent org design sharing one Meko datapack, so every decision can be replayed, challenged, and audited after the fact. The demo exercises the executor and auditor roles live against Meko Cloud.

---

## The problem

Multi-agent systems are fast at producing decisions and terrible at explaining them. When an agent says *"we shipped X because of Y"*, the reasoning is usually scattered across:

- **Chat logs** nobody indexed, tied to session IDs that no longer exist.
- **Ephemeral context** that was truncated, summarized, or lost on restart.
- **Prompt history** that records what was *asked*, not what was *decided*.
- **Handoffs** where Agent A tells Agent B something, and nobody can prove what B actually saw.

The result is four recurring failure modes:

| Failure | Symptom |
|---|---|
| **Amnesia** | A new session can't reconstruct why an earlier choice was made. |
| **Hearsay** | Claims exist without a source, an author, or a timestamp. |
| **Silent drift** | Memory or knowledge changes and no one notices the change. |
| **Unaccountable handoffs** | Work moves between roles with no record of the transfer. |

For an internal team this is annoying. For a regulated workflow, a postmortem, or a customer-facing agent, it is disqualifying. "Trust the model" is not an audit trail.

## The idea

**Show Your Work** runs a small virtual org — six roles, each with its own conversation thread — against a **single shared Meko datapack**. Nothing important lives "in the agent's head." Every goal, constraint, decision, artifact, and challenge is written to the datapack with an actor, a timestamp, and a stated reason, and can be retrieved later by any role.

| Role | Mandate | Primarily writes | Primarily reads |
|---|---|---|---|
| **Founder** | Set the goal and the non-negotiables | Goal brief, constraints, decision traces | Everything |
| **Product Lead** | Turn goals into scoped work | Specs, decision traces, open questions | Founder brief, artifacts |
| **Engineer** | Propose and build the solution | Design notes, artifacts, decision traces | Specs, knowledge, prior decisions |
| **Designer** | Own user-facing behavior and copy | Artifacts, rationale notes | Specs, artifacts |
| **QA** | Try to break the claims | Challenges, contradiction reports | Artifacts, decision traces |
| **Auditor** | Reconstruct and rule on the record | Audit report, findings, EXP ledger entries | Everything, read-only on content |

The key design choice: **the Auditor is not special.** It uses the same retrieval surface as every other role. Auditability is a property of the datapack, not of a privileged admin console.

## Architecture

```
                       ┌──────────────────────────────────────────┐
                       │              CLI  /  demo.py             │
                       │   act1_plan   act2_build   act3_audit    │
                       └───────────────────┬──────────────────────┘
                                           │  role turns
                    ┌──────────────────────┼──────────────────────┐
                    │                      │                      │
              ┌─────▼─────┐          ┌─────▼─────┐          ┌─────▼─────┐
              │  Founder  │          │ Engineer  │          │  Auditor  │
              │  Product  │          │ Designer  │          │    QA     │
              └─────┬─────┘          └─────┬─────┘          └─────┬─────┘
                    │                      │                      │
                    └──────────┬───────────┴──────────┬───────────┘
                               │  MekoClient (one client, one datapack)
                               ▼
        ┌──────────────────────────────────────────────────────────────┐
        │                     MEKO DATAPACK  (shared)                  │
        │                                                              │
        │  conversations   decision traces (parent-linked)               │
        │  memory          facts, constraints, preferences + provenance│
        │  knowledge       indexed docs, specs, external references    │
        │  artifacts       audit report (JSON, content-hashed)      │
        │  decision traces actor → claim → evidence → alternatives     │
        │  audit ledger    rule findings + EXP events                  │
        └──────────────────────────────────────────────────────────────┘
                               │
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
        ┌───────────┐   ┌─────────────┐   ┌──────────────┐
        │  Mock      │   │ Meko Cloud  │   │ Self-hosted  │
        │  backend   │   │ (free tier) │   │ Meko server  │
        └───────────┘   └─────────────┘   └──────────────┘
```

The mock backend implements the same client interface as cloud and self-hosted, so the demo runs with zero credentials and the audit logic is identical in all three modes.

## How Meko is used

Meko is the context layer; nothing in the audit story lives only in
process memory when running against the cloud:

- **Datapack** — `show-your-work`, resolved or created via REST
  (`ensure_datapack`). The unit of sharing for all roles.
- **Decision traces** — MCP `conversation_create` +
  `conversation_add_message`, one structured JSON payload per trace
  (actor, role, action, claim, evidence, sources, confidence,
  parent_id, exp_refs).
- **Memory** — `memory_add` / `memory_search` hold evidence and
  lessons (e.g. EXP-001); the auditor checks claims against stored
  memory for numeric/polarity contradictions.
- **Context search** — `context_search` is the auditor's retrieval
  surface for replay and metrics.
- **Artifacts** — `artifact_put` stores `audit-report.json` (10
  decision traces, verdicts, interceptions) in the datapack.

## The three-act demo

**Act 1 — Block, then approve.** Executor claims "revenue grew 47%"
with no source; auditor blocks it (risk 0.45). Resubmitted with the
Q3 finance report as evidence, it is approved. Claim, block,
resubmission, and approval form a parent-linked chain of four traces.

**Act 2 — Lesson escalation.** Auditor stores lesson EXP-001 in Meko
memory. Three similar unsupported claims escalate notice -> warn ->
systemic, each recorded as submit + experience-check traces.

**Act 3 — Replay and report.** The approval chain is replayed
(length 3), an audit report over 10 decision traces is stored as a
Meko artifact, and illustrative token metrics are printed. A fresh
client can then search the datapack and find the evidence and lesson
(see the READBACK lines in `docs/evidence/meko-cloud-run.log`).

Six roles are the org design (table above); executor and auditor act
in the demo.

## Quickstart

**Requirements:** Python 3.11+ and the standard library only. There is no install step, no `pyproject.toml`, and nothing to `pip install`.

### Run the demo (no setup needed)

    python3 -m src.demo            # auto: Meko Cloud if MEKO_API_KEY set, else labelled mock
    python3 -m src.demo --mode mcp # force Meko Cloud (requires MEKO_API_KEY)
    python3 -m src.demo --mode mock
    python3 -m src.demo --act 1    # one act (1, 2, or 3)
    python3 -m src.demo --json     # machine-readable metrics

### Run the tests

    python3 -m unittest discover -s tests -v   # 20 tests

### Connect to Meko Cloud (optional)

1. Sign up at https://cloud.mekodata.ai — free, no credit card.
2. In the portal, open **Settings > API Keys** and create a key. It starts with `mko_tkn_` and is shown only once, so copy it immediately.
3. Export it. **Never commit `MEKO_API_KEY` to the repo.**

    export MEKO_API_KEY='mko_tkn_...'

Then either create a datapack in the portal, or let the client create/find it for you:

    from src.meko_client import MekoClient

    c = MekoClient()  # auto: mock without key, mcp with key
    c.ensure_datapack("show-your-work")
    c.add_memory("budget is fixed", tags=["constraint"], agent="boss")
    print(c.search_memory("budget"))
    print(c.context_search("budget"))

`ensure_datapack(name)` creates or finds the datapack via REST and sets `datapack_id` on the client.

### Configuration

| Variable | Purpose |
| --- | --- |
| `MEKO_API_KEY` | Key from Settings > API Keys (`mko_tkn_...`). Never commit it. |
| `MEKO_DATAPACK_ID` | Datapack to target, if you don't want the client to create/find one. |
| `MEKO_MODE` | `mock` \| `mcp` \| `rest` \| `auto`. `auto` means mock without a key, mcp with one. |
| `MEKO_MCP_URL` | Override the MCP endpoint. Default `https://mcp.mekodata.ai/mcp`; local self-hosted is `http://127.0.0.1:7777/mcp`. |
| `MEKO_REST_URL` | Override the REST base URL. Default `https://api.mekodata.ai/api/v1`. |

`rest` mode is hybrid: datapacks and artifacts go over REST, while memory, conversations, and knowledge search go over MCP. That split is Meko's own, and `MEKO_MODE=rest` follows it.

### Backends: cloud and mock

With `MEKO_API_KEY` set, the demo runs against Meko Cloud (`--mode mcp`,
the default in auto mode): traces, memories, context search, and the
audit-report artifact all go to the `show-your-work` datapack. This was
verified live on 2026-12-30; the sanitized run log, including a
fresh-client readback, is in `docs/evidence/meko-cloud-run.log`.
Without a key, auto mode falls back to a local in-memory mock and says
so on its first output line. Trace ids are random 12-hex ids linked by
parent pointers; no hash chain or append-only guarantee is claimed.

## Token-savings methodology

The claim is narrow and testable: **an auditable org should spend fewer input tokens re-reading its own history, not more.**

Two paths are compared over the same scenario:

1. **Baseline (full replay).** Every turn re-sends the entire conversation history plus all artifacts produced so far. This is what a naive multi-agent loop does.
2. **Audited path (datapack retrieval).** Each turn retrieves only the memory entries, knowledge chunks, artifacts, and decision traces relevant to that role and that turn, via the Meko datapack.

The measurement is:

```
savings = 1 - (sum of input tokens on audited path)
            / (sum of input tokens on baseline path)
```

Input tokens are counted **before** the model call, from the assembled prompt, not estimated from character counts. The audited path's retrieval overhead (query construction + returned snippets) is counted in full. Both paths run the same number of turns, the same roles, and the same scripted content.

**Honest caveats:**

- Savings grow with history length and shrink with aggressive retrieval; the crossover point depends on your chunking and your memory pruning policy.
- The audited path trades tokens for latency (retrieval calls) and for storage (the datapack).
- Mock-mode numbers are computed from the scripted fixture and are labeled as such in the report. They are illustrative of the *shape* of the effect, not a benchmark of Meko.
- If your baseline is already well-scoped, the savings will be smaller — and the audit trail is still the reason to do it.

## Audit rules

The Auditor evaluates these rules over the datapack. Severity drives whether a finding blocks the run.

| ID | Rule | Severity | What it checks |
|---|---|---|---|
| **A01** | Trace completeness | High | Every artifact version has a linked decision trace with actor, timestamp, and at least one evidence item. |
| **A02** | Evidence provenance | High | Every `evidence[]` entry resolves to a real memory, knowledge, artifact, or turn ID in the datapack. |
| **A03** | Orphan claim | Medium | A claim in a decision trace or artifact has no supporting evidence and no explicit `assumption` flag. |
| **A04** | Constraint violation | High | An artifact contradicts a memory entry marked as a non-negotiable constraint. |
| **A05** | Silent memory drift | High | A memory entry changed value without a superseding trace naming the contradiction and the author. |
| **A06** | Undocumented handoff | Medium | Work moved between roles without a decision trace or artifact linking the two. |
| **A07** | Alternatives omission | Low | A decision marked `reversibility: low` lists fewer than two considered alternatives. |
| **A08** | Stale knowledge | Medium | A decision cites knowledge that has since been superseded, with no note acknowledging the change. |
| **A09** | Unresolved challenge | High | QA raised a contradiction that was neither resolved by a trace nor explicitly escalated. |
| **A10** | Role scope breach | Medium | A role wrote to a resource outside its declared mandate (e.g. QA editing an artifact). |
| **A11** | Replay gap | High | Replaying conversations in order does not reproduce the recorded artifact versions. |
| **A12** | Report completeness | Low | The audit report itself omits a rule ID or a finding's evidence pointer. |

Each finding records: rule ID, severity, affected resource, the turn or trace that triggered it, and a suggested remediation. Findings are written to the ledger so the next run can see what was already flagged.

## EXP experience system

EXP is the org's incentive layer: it makes auditability the path of least resistance rather than an afterthought.

**Earning:**

| Event | EXP |
|---|---|
| Decision trace with ≥2 evidence items | +10 |
| Artifact version linked to a trace | +5 |
| Challenge raised with a resolvable citation | +8 |
| Challenge resolved by a new trace | +12 |
| Handoff documented | +4 |
| Audit rule passed with zero findings for a role | +15 |

**Losing:**

| Event | EXP |
|---|---|
| A03 orphan claim | −5 |
| A05 silent memory drift | −15 |
| A06 undocumented handoff | −8 |
| A09 unresolved challenge | −12 |
| A10 role scope breach | −10 |

**Levels** are descriptive, not competitive: `0–49 Draft`, `50–149 Accountable`, `150–349 Audited`, `350+ Show Your Work`. Levels are per-role and per-run; the ledger keeps the history so you can see which role carried the audit burden and which one generated the findings.

EXP does not gate any functionality. It is a signal you can read off the datapack — and a gentle nudge toward writing the trace *while* you make the decision, instead of reconstructing it later.

## Roadmap

- **v0.2** — Datapack diffing: compare two runs and show which decisions changed and why.
- **v0.2** — Export to a standalone, human-readable audit bundle (Markdown + JSON) with no Meko dependency.
- **v0.3** — Rule plugins: load custom audit rules from a local file, with the same finding schema.
- **v0.3** — Retrieval tuning: chunk-size and top-k sweeps, with a reproducible token-savings harness so the numbers are yours, not ours.
- **v0.4** — Multi-org scenarios: two datapacks, one shared contract, and an Auditor that checks cross-org handoffs.
- **v0.4** — Streaming audit: flag A05 and A09 as they happen instead of at the end of the act.
- **Later** — A small web viewer for the datapack timeline; nothing in the core depends on it.

Non-goals: a hosted service, a model router, or a general-purpose agent framework. Show Your Work is the audit layer you can put in front of whatever agents you already run.

## License

MIT. See `LICENSE` for the full text. Use it, fork it, ship it, and — ideally — show your work.
## Judging map (ContextCon)

| Criterion | Evidence in this repo |
|---|---|
| Use of Meko (30%) | Live MCP run against datapack `show-your-work`: traces, memory, context search, artifact. Sanitized log: `docs/evidence/meko-cloud-run.log` |
| Impact (25%) | Unsupported claims blocked before approval; repeated patterns escalate instead of repeating |
| Technical (20%) | Stdlib-only Python, 20 unit tests, one-command demo, mock fallback labelled |
| Innovation (15%) | Lesson memory that escalates severity across occurrences, shared by all roles |
| Presentation (10%) | Under-5-minute recorded demo of the real cloud run; script in `docs/demo-script.md` |

Auditability brief: the audit report covers 10 decision traces (plus
the report trace itself) and is stored in Meko as `audit-report.json`,
with a trace index mapping each trace id to its action and parent.

## Limitations

- Parent-linked random trace ids; no hash chain, no tamper-evidence,
  and no append-only guarantee.
- Six-role org is the design; executor and auditor act in the demo.
- Token figures are an illustrative heuristic, not billing.
- The auditor's contradiction check is keyword/number/polarity
  heuristics, not semantic verification of evidence.
