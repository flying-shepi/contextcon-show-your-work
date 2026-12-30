"""Show Your Work - audit, trace and experience layer.

Six-role agent org (boss, coordinator, research, executor, qa, auditor)
sharing one Meko datapack.  Every decision is written to a ``TraceLog`` so
any claim can be replayed end-to-end, audited against evidence and sources,
and checked against stored memory and prior experience.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator, Mapping, Protocol, Sequence

__all__ = [
    "Role",
    "DecisionTrace",
    "ReplayResult",
    "MekoClientLike",
    "TraceLog",
    "AuditVerdict",
    "ExperienceHit",
    "Auditor",
]


def _as_str_list(value):
    """Normalize str/sequence/None to list[str]."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    try:
        return [str(v) for v in value if str(v).strip()]
    except TypeError:
        return [str(value)]


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
class Role(str, Enum):
    """The six seats of the Show Your Work agent org."""

    BOSS = "boss"
    COORDINATOR = "coordinator"
    RESEARCH = "research"
    EXECUTOR = "executor"
    QA = "qa"
    AUDITOR = "auditor"


# ---------------------------------------------------------------------------
# Meko client protocol (duck-typed)
# ---------------------------------------------------------------------------
class MekoClientLike(Protocol):
    """Minimal surface of the shared Meko datapack client."""

    def add_decision_trace(self, trace: dict[str, Any]) -> Any: ...

    def search_traces(self, query: str, **kwargs: Any) -> Sequence[Any]: ...

    def add_memory(self, key: str, value: Any) -> Any: ...

    def search_memory(self, query: str, **kwargs: Any) -> Sequence[Any]: ...


# ---------------------------------------------------------------------------
# Traces
# ---------------------------------------------------------------------------
@dataclass
class DecisionTrace:
    """One decision, claim or action taken by one agent."""

    id: str
    agent: str
    role: Role
    action: str
    claim: str
    evidence: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    confidence: float = 0.5
    timestamp: float = field(default_factory=time.time)
    parent_id: str | None = None
    exp_refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        role = self.role.value if isinstance(self.role, Role) else str(self.role)
        return {
            "id": self.id,
            "agent": self.agent,
            "role": role,
            "action": self.action,
            "claim": self.claim,
            "evidence": list(self.evidence),
            "sources": list(self.sources),
            "confidence": float(self.confidence),
            "timestamp": float(self.timestamp),
            "parent_id": self.parent_id,
            "exp_refs": list(self.exp_refs),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DecisionTrace":
        raw_role = data.get("role", Role.AUDITOR)
        role = raw_role if isinstance(raw_role, Role) else Role(str(raw_role))
        parent = data.get("parent_id")
        return cls(
            id=str(data["id"]),
            agent=str(data["agent"]),
            role=role,
            action=str(data["action"]),
            claim=str(data["claim"]),
            evidence=[str(e) for e in (data.get("evidence") or [])],
            sources=[str(s) for s in (data.get("sources") or [])],
            confidence=float(data.get("confidence", 0.5)),
            timestamp=float(data.get("timestamp", time.time())),
            parent_id=str(parent) if parent else None,
            exp_refs=[str(e) for e in (data.get("exp_refs") or [])],
        )


@dataclass
class ReplayResult:
    """Ordered parent chain plus a human-readable timeline."""

    chain: list[DecisionTrace] = field(default_factory=list)
    timeline: str = ""

    def __iter__(self) -> Iterator[Any]:
        yield self.chain
        yield self.timeline

    def __len__(self) -> int:
        return len(self.chain)


# ---------------------------------------------------------------------------
# Trace log
# ---------------------------------------------------------------------------
class TraceLog:
    """Shared, replayable decision log backed by a Meko datapack."""

    def __init__(self, client: MekoClientLike) -> None:
        self.client = client
        self._cache: dict[str, DecisionTrace] = {}

    # -- writing ---------------------------------------------------------
    def record(
        self,
        role: Role | str,
        agent: str,
        action: str,
        claim: str,
        evidence: Sequence[str] | None = None,
        sources: Sequence[str] | None = None,
        confidence: float = 0.5,
        parent_id: str | None = None,
        exp_refs: Sequence[str] | None = None,
        trace_id: str | None = None,
    ) -> DecisionTrace:
        trace = DecisionTrace(
            id=trace_id or uuid.uuid4().hex[:12],
            agent=str(agent),
            role=role if isinstance(role, Role) else Role(str(role)),
            action=str(action),
            claim=str(claim),
            evidence=_as_str_list(evidence),
            sources=_as_str_list(sources),
            confidence=float(confidence),
            timestamp=time.time(),
            parent_id=parent_id,
            exp_refs=[str(e) for e in (exp_refs or [])],
        )
        self._cache[trace.id] = trace
        self.client.add_decision_trace(trace.to_dict())
        return trace

    # -- reading ---------------------------------------------------------
    def get(self, trace_id: str | None) -> DecisionTrace | None:
        if not trace_id:
            return None
        cached = self._cache.get(trace_id)
        if cached is not None:
            return cached
        try:
            raw_results = self.client.search_traces(trace_id) or []
        except Exception:  # datapack may not index by id
            return None
        for raw in raw_results:
            trace = _coerce_trace(raw)
            if trace is None:
                continue
            self._cache.setdefault(trace.id, trace)
            if trace.id == trace_id:
                return trace
        return None

    def search(self, query: str, limit: int = 20) -> list[DecisionTrace]:
        needle = query.strip().lower()
        found: dict[str, DecisionTrace] = {}
        try:
            raw_results = self.client.search_traces(query) or []
        except Exception:
            raw_results = []
        for raw in raw_results:
            trace = _coerce_trace(raw)
            if trace is not None:
                found[trace.id] = trace
                self._cache.setdefault(trace.id, trace)
        for trace in self._cache.values():
            haystack = f"{trace.claim} {trace.action} {trace.agent}".lower()
            if needle and needle in haystack:
                found.setdefault(trace.id, trace)
        ordered = sorted(found.values(), key=lambda t: t.timestamp)
        return ordered[:limit] if limit > 0 else ordered

    def remember(self, key: str, value: Any) -> None:
        try:
            self.client.add_memory(key, value)
        except TypeError:
            try:
                self.client.add_memory({"key": key, "value": value})
            except TypeError:
                self.client.add_memory(f"{key}: {value}")

    def recall(self, query: str, limit: int = 5) -> list[str]:
        try:
            raw_results = self.client.search_memory(query) or []
        except Exception:
            return []
        texts = [t for t in (_memory_text(r) for r in raw_results) if t]
        return texts[:limit] if limit > 0 else texts

    # -- replay ----------------------------------------------------------
    def chain(self, trace_id: str) -> list[DecisionTrace]:
        ordered: list[DecisionTrace] = []
        seen: set[str] = set()
        current = self.get(trace_id)
        while current is not None and current.id not in seen:
            seen.add(current.id)
            ordered.append(current)
            current = self.get(current.parent_id) if current.parent_id else None
        ordered.reverse()
        return ordered

    def replay(self, trace_id: str) -> ReplayResult:
        chain = self.chain(trace_id)
        return ReplayResult(chain=chain, timeline=_format_timeline(chain))


# ---------------------------------------------------------------------------
# Audit primitives
# ---------------------------------------------------------------------------
@dataclass
class AuditVerdict:
    approved: bool
    reasons: list[str] = field(default_factory=list)
    risk_score: float = 0.0
    trace_id: str | None = None


@dataclass
class ExperienceHit:
    exp_id: str
    pattern: str
    lesson: str
    occurrences: int
    severity: str  # "notice" | "warn" | "systemic"


class Auditor:
    """Applies the Show Your Work evidence rules to claims."""

    CONFIDENCE_FLOOR = 0.6
    RISK_WEIGHTS = {
        "numeric_no_source": 0.45,
        "low_confidence": 0.40,
        "contradiction": 0.50,
        "superlative": 0.15,
        "exp_repeat": 0.20,
        "exp_systemic": 0.55,
    }

    def __init__(self, log: TraceLog, confidence_floor: float | None = None) -> None:
        self.log = log
        if confidence_floor is not None:
            self.CONFIDENCE_FLOOR = float(confidence_floor)
        self._experience: dict[str, dict[str, Any]] = {}

    # -- core audit ------------------------------------------------------
    def audit_claim(
        self,
        claim: str,
        evidence: Sequence[str] | None = None,
        sources: Sequence[str] | None = None,
        *,
        confidence: float = 0.7,
        agent: str = "auditor",
        role: Role | str = Role.AUDITOR,
        action: str = "audit_claim",
        parent_id: str | None = None,
        record: bool = True,
    ) -> AuditVerdict:
        ev = _as_str_list(evidence)
        src = _as_str_list(sources)
        reasons: list[str] = []
        blocked = False
        risk = 0.0

        numbers = _numeric_tokens(claim)
        if numbers and not src:
            blocked = True
            risk += self.RISK_WEIGHTS["numeric_no_source"]
            reasons.append(f"block: numeric claim without source ({', '.join(numbers[:3])})")

        if confidence < self.CONFIDENCE_FLOOR and not ev:
            blocked = True
            risk += self.RISK_WEIGHTS["low_confidence"]
            reasons.append(
                f"block: confidence {confidence:.2f} below floor "
                f"{self.CONFIDENCE_FLOOR:.2f} with no evidence"
            )

        superlatives = _superlatives_in(claim)
        if superlatives and not src:
            risk += self.RISK_WEIGHTS["superlative"]
            reasons.append(f"warn: unverified superlative(s): {', '.join(superlatives)}")

        for memory in self._memory_conflicts(claim):
            blocked = True
            risk += self.RISK_WEIGHTS["contradiction"]
            reasons.append(f"flag: claim contradicts stored memory: {_shorten(memory)}")

        exp_refs: list[str] = []
        for hit in self.check_against_experience(claim):
            exp_refs.append(hit.exp_id)
            if hit.severity == "warn":
                risk += self.RISK_WEIGHTS["exp_repeat"]
                reasons.append(
                    f"warn: recurring pattern '{hit.pattern}' x{hit.occurrences}: {hit.lesson}"
                )
            elif hit.severity == "systemic":
                blocked = True
                risk += self.RISK_WEIGHTS["exp_systemic"]
                reasons.append(
                    f"systemic: pattern '{hit.pattern}' x{hit.occurrences}: {hit.lesson}"
                )
            else:
                reasons.append(f"info: pattern '{hit.pattern}' matches {hit.exp_id}")

        verdict = AuditVerdict(
            approved=not blocked,
            reasons=reasons,
            risk_score=round(min(1.0, risk), 3),
        )
        if record:
            trace = self.log.record(
                role=role,
                agent=agent,
                action=action,
                claim=claim,
                evidence=ev,
                sources=src,
                confidence=confidence,
                parent_id=parent_id,
                exp_refs=exp_refs,
            )
            verdict.trace_id = trace.id
        return verdict

    # -- experience ------------------------------------------------------
    def record_lesson(self, exp_id: str, pattern: str, lesson: str) -> dict[str, Any]:
        record = self._experience.get(exp_id)
        if record is None:
            record = {"exp_id": exp_id, "occurrences": 0, "hits": []}
            self._experience[exp_id] = record
        record["pattern"] = str(pattern)
        record["lesson"] = str(lesson)
        record["keywords"] = _keywords(pattern)
        self.log.remember(f"exp:{exp_id}", {"pattern": pattern, "lesson": lesson})
        return record

    def check_against_experience(self, claim: str) -> list[ExperienceHit]:
        claim_kw = set(_keywords(claim))
        hits: list[ExperienceHit] = []
        for record in self._experience.values():
            pattern_kw = set(record.get("keywords") or [])
            if not claim_kw or not pattern_kw:
                continue
            overlap = claim_kw & pattern_kw
            ratio = len(overlap) / max(1, len(pattern_kw))
            if len(overlap) < 2 and ratio < 0.5:
                continue
            record["occurrences"] += 1
            record["hits"].append(claim)
            n = int(record["occurrences"])
            severity = "notice" if n <= 1 else ("warn" if n == 2 else "systemic")
            hits.append(
                ExperienceHit(
                    exp_id=record["exp_id"],
                    pattern=record["pattern"],
                    lesson=record["lesson"],
                    occurrences=n,
                    severity=severity,
                )
            )
        return hits

    # -- replay passthrough ---------------------------------------------
    def replay(self, trace_id: str) -> ReplayResult:
        return self.log.replay(trace_id)

    # -- internals -------------------------------------------------------
    def _memory_conflicts(self, claim: str) -> list[str]:
        claim_kw = set(_keywords(claim))
        if len(claim_kw) < 2:
            return []
        conflicts: list[str] = []
        for memory in self.log.recall(claim):
            overlap = len(claim_kw & set(_keywords(memory)))
            same_figure = bool(_numbers(claim) & _numbers(memory))
            if overlap < 2 and not (same_figure and overlap >= 1):
                continue
            # Polarity alone is too weak: an auto-extracted memory like
            # "no period was specified" is missing context, not a denial.
            # Count it only when both sides cite the same figure.
            if _numeric_conflict(claim, memory) or (
                same_figure and _polarity_conflict(claim, memory)
            ):
                if memory not in conflicts:
                    conflicts.append(memory)
        return conflicts


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------
_WORD_RE = re.compile(r"[a-z0-9']+")
_NUMERIC_RE = re.compile(
    r"\d[\d,]*(?:\.\d+)?\s*(?:%|percent|per cent|bn|billion|million|thousand|x|k|m)?",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "have",
        "has", "had", "was", "were", "are", "our", "your", "their", "its",
        "but", "not", "all", "any", "can", "will", "would", "should", "than",
        "then", "them", "they", "there", "here", "about", "over", "under",
    }
)
_NEGATIONS = frozenset(
    {
        "not", "no", "never", "none", "cannot", "can't", "isn't", "aren't",
        "doesn't", "don't", "didn't", "won't", "without", "nor", "neither",
    }
)
_SUPERLATIVES = (
    "best", "greatest", "fastest", "strongest", "leading", "world-class",
    "world class", "number one", "#1", "always", "never", "guaranteed",
    "unbeatable", "revolutionary", "unparalleled", "first-ever",
    "industry-leading", "cutting-edge",
)


def _keywords(text: str) -> list[str]:
    words = [w for w in _WORD_RE.findall(str(text).lower()) if len(w) >= 3 and w not in _STOPWORDS]
    return list(dict.fromkeys(words))


def _numeric_tokens(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip() for m in _NUMERIC_RE.finditer(str(text))))


def _superlatives_in(text: str) -> list[str]:
    lowered = str(text).lower()
    found: list[str] = []
    for term in _SUPERLATIVES:
        pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
        if term not in found and re.search(pattern, lowered):
            found.append(term)
    return found


def _numbers(text: str) -> set[str]:
    return {t.replace(",", "").replace(" ", "").lower() for t in _numeric_tokens(text)}


def _numeric_conflict(a: str, b: str) -> bool:
    na, nb = _numbers(a), _numbers(b)
    return bool(na and nb and na.isdisjoint(nb))


def _polarity_conflict(a: str, b: str) -> bool:
    return _has_negation(a) != _has_negation(b)


_STRONG_NEGATIONS = _NEGATIONS - {"no", "without", "nor", "neither"}


def _has_negation(text: str) -> bool:
    return any(w in _STRONG_NEGATIONS for w in _WORD_RE.findall(str(text).lower()))


def _shorten(text: str, limit: int = 120) -> str:
    clean = " ".join(str(text).split())
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def _memory_text(item: Any) -> str:
    if item is None:
        return ""
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping):
        for key in ("text", "value", "content", "memory", "note"):
            if item.get(key):
                return str(item[key])
        return str(dict(item))
    text = getattr(item, "text", None)
    if isinstance(text, str) and text:
        return text
    return str(item)


def _coerce_trace(raw: Any) -> DecisionTrace | None:
    if isinstance(raw, DecisionTrace):
        return raw
    data: Mapping[str, Any] | None = None
    if isinstance(raw, Mapping):
        data = raw
    elif hasattr(raw, "__dict__"):
        data = vars(raw)
    if data is None:
        return None
    try:
        return DecisionTrace.from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None


def _format_timeline(chain: Sequence[DecisionTrace]) -> str:
    if not chain:
        return "(no trace found)"
    lines: list[str] = []
    for idx, trace in enumerate(chain):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(trace.timestamp))
        pad = "  " * idx
        lines.append(
            f"{pad}[{idx}] {stamp} | {trace.role.value}/{trace.agent} | {trace.action}"
        )
        lines.append(f"{pad}     claim: {_shorten(trace.claim, 160)}")
        lines.append(
            f"{pad}     confidence={trace.confidence:.2f} "
            f"evidence={len(trace.evidence)} sources={len(trace.sources)}"
        )
    return "\n".join(lines)