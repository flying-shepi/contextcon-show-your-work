# Demo script — Show Your Work (real Meko Cloud run, under 5 minutes)

One command drives the whole demo. With a Meko API key it runs against
Meko Cloud; without one it falls back to a clearly labelled local mock.

```bash
export MEKO_API_KEY=<redacted>   # cloud.mekodata.ai > Settings > API Keys
python3 -m src.demo --mode mcp
```

Verified live run: `docs/evidence/meko-cloud-run.log`
(datapack `show-your-work`, endpoint `https://mcp.mekodata.ai/mcp`).

| Time | Voiceover | On screen |
|---|---|---|
| 0:00-0:25 | "Multi-agent systems produce decisions fast and explain them badly. Show Your Work makes every claim carry its evidence, its author, and its verdict - in one shared Meko datapack." | Title, then terminal |
| 0:25-0:45 | "This is a real run against Meko Cloud, not a mock. The first line names the backend and the datapack it resolved." | `[MEKO] backend=mcp datapack=show-your-work datapack_id=...` |
| 0:45-1:40 | "Act one. The executor claims revenue grew 47 percent, with no source. The auditor blocks it - numeric claim without source, risk 0.45. Claim and block are both written to the datapack as decision traces." | Act 1 BLOCKED lines |
| 1:40-2:20 | "Resubmitted with the Q3 finance report as evidence, the same claim is approved. The parent chain links claim, block, resubmission, and approval - four trace ids, replayable in order." | APPROVED + parent chain |
| 2:20-3:20 | "Act two. The auditor stores lesson EXP-001 in Meko memory: numeric claims need a source. Three similar unsupported claims escalate - notice, warn, then systemic." | Act 2 escalation lines |
| 3:20-4:10 | "Act three replays the approval chain and writes an audit report - ten decision traces - back into Meko as an artifact. Token figures are an illustrative heuristic, not billing." | Replay + audit report line |
| 4:10-4:40 | "A fresh client with no local state searches the datapack and finds the evidence and the lesson. The record survives the session." | READBACK lines |
| 4:40-5:00 | "Show Your Work: every claim, every verdict, every time - on Meko." | Repo URL end card |

## Honesty notes (keep in the video description)

- Six roles are the org design; executor and auditor act in this demo.
- Trace ids are random 12-hex ids linked by parent pointers. No hash
  chain and no append-only guarantee is claimed.
- Token numbers: naive = 6 x 12,000 assumed; shared =
  `len(str(context_search))//4 + 800`. Illustrative only, not billing.
- No UI and no replay button; replay is the Act 3 terminal output.
- Mock mode (`--mode mock`, or auto without a key) is local, in-memory,
  and says so on its first line.
