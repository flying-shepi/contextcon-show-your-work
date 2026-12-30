"""Deterministic three-act demo of the Meko audit loop (stdlib only)."""

from __future__ import annotations

import argparse
import json
import sys

try:  # package import
    from .meko_client import MekoClient
    from .audit import TraceLog, Auditor, Role
except ImportError:  # direct script execution
    from meko_client import MekoClient
    from audit import TraceLog, Auditor, Role


NAIVE_AGENTS = 6
NAIVE_TOKENS_PER_AGENT = 12000
PROMPT_OVERHEAD = 800

BLOCK_CLAIM = "revenue grew 47%"
SOURCES = ["Q3 finance report"]
EVIDENCE = "Q3 finance report shows revenue up 47% year over year"
LESSON_ID = "EXP-001"
LESSON_PATTERN = "unverified numbers revenue report"
LESSON_TEXT = "Numeric claims need an attached source before they are approved."
SIMILAR_CLAIMS = (
    "revenue report numbers grew 52% in Q3",
    "unverified revenue report numbers grew 61%",
    "revenue report numbers unverified, up 73%",
)
ESCALATED = {"warn", "warning", "systemic", "block", "blocked"}


def _role(name):
    """Resolve a Role member by name, falling back gracefully."""
    member = getattr(Role, name.upper(), None)
    if member is not None:
        return member
    try:
        for candidate in Role:
            if str(getattr(candidate, "name", candidate)).lower() == name.lower():
                return candidate
            if str(getattr(candidate, "value", candidate)).lower() == name.lower():
                return candidate
        return next(iter(Role))
    except Exception:
        return name


def _label(role):
    return str(getattr(role, "name", role)).upper()


def say(role, text, indent=0):
    print(f"{'  ' * indent}[{_label(role):<10}] {text}")


def banner(title):
    print()
    print("=" * 66)
    print(title)
    print("=" * 66)


def _risk(verdict):
    value = getattr(verdict, "risk_score", None)
    return f"{float(value):.2f}" if isinstance(value, (int, float)) else str(value)


def build_context(mode="auto", client=None):
    """Build demo state. mode=auto: Meko Cloud when MEKO_API_KEY is set,
    otherwise the local in-memory mock (labelled as such in output)."""
    client = client or MekoClient(mode=mode)
    if client.mode != "mock":
        datapack_id = client.ensure_datapack("show-your-work")
        print(f"[MEKO      ] backend={client.mode} datapack=show-your-work "
              f"datapack_id={datapack_id}")
    else:
        print("[MEKO      ] backend=mock (local in-memory, no cloud calls; "
              "set MEKO_API_KEY for Meko Cloud)")
    log = TraceLog(client)
    aud = Auditor(log)
    return {
        "client": client,
        "log": log,
        "aud": aud,
        "executor": _role("executor"),
        "auditor": _role("auditor"),
        "interceptions": 0,
        "last_trace_id": None,
        "metrics": {},
    }


def act1(ctx, verbose=True):
    log, aud = ctx["log"], ctx["aud"]
    executor, auditor = ctx["executor"], ctx["auditor"]
    if verbose:
        banner("ACT 1 - BLOCK AN UNSUPPORTED CLAIM, THEN APPROVE IT")

    first = log.record(executor, "executor-1", "submit_claim", BLOCK_CLAIM,
                       evidence=None, sources=None, confidence=0.62, parent_id=None)
    if verbose:
        say(executor, f'claim: "{BLOCK_CLAIM}" (no source) trace={first.id}')

    blocked = aud.audit_claim(BLOCK_CLAIM, None, None, confidence=0.62, parent_id=first.id)
    if verbose:
        status = "APPROVED" if blocked.approved else "BLOCKED"
        say(auditor, f"verdict: {status} risk={_risk(blocked)} trace={blocked.trace_id}")
        for reason in (blocked.reasons or []):
            print(f"             - {reason}")
    if not blocked.approved:
        ctx["interceptions"] += 1

    second = log.record(executor, "executor-1", "resubmit_claim", BLOCK_CLAIM,
                        evidence=EVIDENCE, sources=SOURCES, confidence=0.9,
                        parent_id=first.id)
    if verbose:
        say(executor, f'resubmit: "{BLOCK_CLAIM}" sources={SOURCES} '
                      f'trace={second.id} parent={first.id}')

    approved = aud.audit_claim(BLOCK_CLAIM, EVIDENCE, SOURCES,
                               confidence=0.9, parent_id=second.id)
    if verbose:
        status = "APPROVED" if approved.approved else "BLOCKED"
        say(auditor, f"verdict: {status} risk={_risk(approved)} trace={approved.trace_id}")
        for reason in (approved.reasons or []):
            print(f"             - {reason}")
        chain = [first.id, getattr(blocked, "trace_id", None),
                 second.id, getattr(approved, "trace_id", None)]
        say(auditor, "parent chain: " + " -> ".join(str(x) for x in chain if x is not None))
    if not approved.approved:
        ctx["interceptions"] += 1

    ctx["client"].add_memory(EVIDENCE, ["revenue", "report", "approved"], "executor-1")
    ctx["last_trace_id"] = getattr(approved, "trace_id", None) or second.id
    ctx["act1_trace_id"] = ctx["last_trace_id"]
    ctx["verdicts"] = {"blocked": 0 if blocked.approved else 1,
                       "approved": 1 if approved.approved else 0}
    return ctx["last_trace_id"]


def act2(ctx, verbose=True):
    aud = ctx["aud"]
    auditor = ctx["auditor"]
    if verbose:
        banner("ACT 2 - LESSON MEMORY AND SEVERITY ESCALATION")

    aud.record_lesson(LESSON_ID, LESSON_PATTERN, LESSON_TEXT)
    if verbose:
        say(auditor, f'recorded lesson {LESSON_ID}: pattern="{LESSON_PATTERN}"')

    previous = None
    for index, claim in enumerate(SIMILAR_CLAIMS, start=1):
        if verbose:
            say(ctx["executor"], f'candidate claim #{index}: "{claim}"')
        submitted = ctx["log"].record(
            ctx["executor"], "executor-1", "submit_claim", claim,
            evidence=None, sources=None, confidence=0.6,
            parent_id=ctx["last_trace_id"], exp_refs=[LESSON_ID])
        hits = aud.check_against_experience(claim) or []
        severity = str(getattr(hits[0], "severity", "none")) if hits else "none"
        verdict = ctx["log"].record(
            auditor, "auditor", "experience_check", claim,
            evidence=[f"{LESSON_ID} severity={severity}"],
            sources=None, confidence=0.9, parent_id=submitted.id,
            exp_refs=[LESSON_ID])
        ctx["last_trace_id"] = verdict.id
        if not hits:
            if verbose:
                say(auditor, "no experience hits")
            continue
        for hit in hits:
            severity = str(getattr(hit, "severity", "unknown"))
            if verbose:
                say(auditor,
                    f"hit {hit.exp_id} severity={severity} "
                    f"occurrences={hit.occurrences} pattern=\"{hit.pattern}\"")
                if previous is not None and severity.lower() != previous.lower():
                    print(f"             !! ESCALATION NOTICE: {previous} -> {severity}")
            if severity.lower() in ESCALATED:
                ctx["interceptions"] += 1
            previous = severity


def act3(ctx, verbose=True):
    client, log = ctx["client"], ctx["log"]
    if verbose:
        banner("ACT 3 - REPLAY AND CONTEXT SHARING METRICS")

    trace_id = ctx.get("act1_trace_id") or ctx["last_trace_id"]
    if trace_id is not None:
        replay = log.replay(trace_id)
        if verbose:
            say(ctx["auditor"], f"replay trace {trace_id}")
            print("-" * 66)
            print(replay.timeline)
            print("-" * 66)
            print(f"chain length: {len(replay.chain)}")

    naive = NAIVE_AGENTS * NAIVE_TOKENS_PER_AGENT
    shared = len(str(client.context_search("revenue report"))) // 4 + PROMPT_OVERHEAD
    saved = naive - shared
    pct = round(100.0 * saved / naive, 2) if naive else 0.0
    metrics = {
        "naive_tokens": naive,
        "shared_tokens": shared,
        "tokens_saved": saved,
        "percent_saved": pct,
        "interceptions": ctx["interceptions"],
    }
    report = build_audit_report(ctx, metrics)
    ctx["report"] = report
    stored = client.store_artifact(
        "audit-report.json", json.dumps(report, indent=2, sort_keys=True),
        content_type="application/json")
    ctx["log"].record(
        ctx["auditor"], "auditor", "audit_report",
        f"audit report: {report['decision_traces']} decision traces, "
        f"{report['interceptions']} interceptions",
        evidence=[f"artifact audit-report.json sha256={stored.get('content_hash', '')[:16]}"],
        sources=None, confidence=1.0, parent_id=trace_id)
    if verbose:
        say(ctx["auditor"], f"audit report: {report['decision_traces']} decision traces, "
                            f"verdicts={report['verdicts']}, "
                            f"artifact=audit-report.json "
                            f"sha256={str(stored.get('content_hash',''))[:16]}")
    ctx["metrics"] = metrics
    if verbose:
        say(ctx["auditor"], f"naive tokens : {naive:,}")
        say(ctx["auditor"], f"shared tokens: {shared:,}")
        say(ctx["auditor"], f"tokens saved : {saved:,} ({pct}%)")
        say(ctx["auditor"], f"interceptions: {ctx['interceptions']}")
    return metrics


def build_audit_report(ctx, metrics):
    """Summarise the run from the trace log (the audit deliverable)."""
    traces = list(ctx["log"]._cache.values())
    actions = {}
    for t in traces:
        actions[t.action] = actions.get(t.action, 0) + 1
    return {
        "project": "Show Your Work",
        "backend": ctx["client"].mode,
        "datapack_id": ctx["client"].datapack_id or None,
        "decision_traces": len(traces),
        "trace_index": [{"id": t.id, "action": t.action, "role": t.role.value,
                         "parent_id": t.parent_id} for t in traces],
        "limitations": "Parent-linked trace ids only; no hash chain and "
                       "no tamper-evidence or append-only guarantee.",
        "actions": actions,
        "verdicts": ctx.get("verdicts", {}),
        "interceptions": ctx["interceptions"],
        "lesson": {"id": LESSON_ID, "pattern": LESSON_PATTERN,
                   "escalation": "notice -> warn -> systemic"},
        "metrics_illustrative": metrics,
        "note": "Token figures are an illustrative heuristic "
                "(naive=6x12000 assumed; shared=len(context_search)//4+800), "
                "not billing data.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Meko audit loop demo")
    parser.add_argument("--act", choices=["1", "2", "3", "all"], default="all",
                        help="act to display (all acts execute to keep state)")
    parser.add_argument("--mode", choices=["auto", "mock", "mcp", "rest"],
                        default="auto",
                        help="backend: auto = Meko Cloud if MEKO_API_KEY set, else mock")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="print the metrics dict as JSON at the end")
    args = parser.parse_args(argv)

    wanted = {1, 2, 3} if args.act == "all" else {int(args.act)}
    ctx = build_context(mode=args.mode)
    for number, fn in ((1, act1), (2, act2), (3, act3)):
        fn(ctx, verbose=number in wanted)
    if args.as_json:
        print()
        print(json.dumps(ctx["metrics"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())