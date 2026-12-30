"""Meko multi-agent shared-context client for the "Show Your Work" project.

Meko (https://mekodata.ai) is a multi-agent shared context layer: datapacks hold
conversations, memories, knowledge, artifacts and decision traces.  This module
wraps the Cloud MCP endpoint (``https://mcp.mekodata.ai/mcp``), the local
self-hosted MCP endpoint (``http://127.0.0.1:7777/mcp``) and the REST API
(``https://api.mekodata.ai/api/v1``) behind one small, dependency-free client.

Configuration is read from the environment:

``MEKO_API_KEY``      API key, prefix ``mko_tkn_``.
``MEKO_DATAPACK_ID``  Default datapack for every call (optional).
``MEKO_MODE``         ``mock`` | ``mcp`` | ``rest`` | ``auto`` (default).
``MEKO_MCP_URL``      Override the MCP endpoint (e.g. the local self-hosted one).

Auto mode selects ``mock`` when no API key is present and ``mcp`` otherwise.
``rest`` mode is hybrid, matching Meko's own split: datapacks and artifacts go
over REST, while memory, conversations and knowledge search stay on MCP.
Mock mode keeps everything in memory, performs naive keyword search and labels
every result with ``mock=True`` so audit records can never be mistaken for real
Meko data.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

CLOUD_MCP_URL = "https://mcp.mekodata.ai/mcp"
LOCAL_MCP_URL = "http://127.0.0.1:7777/mcp"
REST_BASE_URL = "https://api.mekodata.ai/api/v1"
DEFAULT_USER_AGENT = "meko-mcp-installer/1.0"  # documented Meko MCP User-Agent; overridable
MCP_PROTOCOL_VERSION = "2025-03-26"
VALID_MODES = ("auto", "mock", "mcp", "rest")

_LIST_KEYS = ("results", "items", "memories", "hits", "matches", "records",
              "traces", "data", "documents")
_STOPWORDS = frozenset(
    "a an and are as at be by for from in is it of on or that the this to was "
    "were with".split()
)


class MekoError(RuntimeError):
    """Raised for every Meko transport, protocol or tool failure."""

    def __init__(self, message: str, *, code: Any = None, status: int | None = None,
                 payload: Any = None, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.payload = payload
        self.retry_after = retry_after


@dataclass
class Memory:
    """A single memory record stored in a Meko datapack."""

    text: str = ""
    tags: list[str] = field(default_factory=list)
    agent: str = "unknown"
    id: str = ""
    score: float = 0.0
    created_at: str = ""
    mock: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Trace:
    """A decision trace (reasoning record) stored in a Meko datapack."""

    trace: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    title: str = ""
    created_at: str = ""
    score: float = 0.0
    mock: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9_]+", str(text).lower()) if t not in _STOPWORDS]


def _score(query: str, text: str, tags: Iterable[str] = ()) -> float:
    """Naive keyword relevance score used by mock mode."""
    wanted = set(_tokens(query))
    if not wanted:
        return 0.0
    hits = sum(1 for tok in _tokens(text) if tok in wanted)
    tag_hits = sum(1 for tag in tags if wanted & set(_tokens(tag)))
    return float(hits) + 2.0 * float(tag_hits)


def _as_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    if isinstance(item, str):
        return {"text": item}
    return {"value": item}


def _listify(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value]
    return [str(value)]


def _items(payload: Any, _depth: int = 0) -> list[Any]:
    """Normalise a Meko/MCP payload into a flat list of result items."""
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, str):
        return [{"text": payload}] if payload.strip() else []
    if isinstance(payload, dict):
        if _depth < 2:
            for key in _LIST_KEYS:
                if key in payload:
                    value = payload[key]
                    if isinstance(value, list):
                        return value
                    if isinstance(value, dict):
                        nested = _items(value, _depth + 1)
                        if nested:
                            return nested
        return [payload] if payload else []
    return [{"value": payload}]


def _mcp_payload(result: dict[str, Any]) -> Any:
    """Extract the useful payload from an MCP ``tools/call`` result object."""
    structured = result.get("structuredContent")
    if structured is not None:
        return structured
    texts = [c.get("text", "") for c in result.get("content", [])
             if isinstance(c, dict) and c.get("type") == "text"]
    joined = "\n".join(t for t in texts if t).strip()
    if not joined:
        return {}
    try:
        return json.loads(joined)
    except json.JSONDecodeError:
        return {"text": joined}


def _memory_from_item(item: Any) -> Memory:
    data = _as_dict(item)
    return Memory(
        text=str(data.get("text") or data.get("content") or data.get("memory") or ""),
        tags=_listify(data.get("tags")),
        agent=str(data.get("agent") or data.get("agent_id") or "unknown"),
        id=str(data.get("id") or data.get("memory_id") or ""),
        score=float(data.get("score") or data.get("similarity") or 0.0),
        created_at=str(data.get("created_at") or ""),
        mock=bool(data.get("mock", False)),
        raw=dict(data),
    )


def _resolve_mode(mode: str | None, api_key: str) -> str:
    choice = (mode or os.getenv("MEKO_MODE") or "auto").strip().lower()
    if choice not in VALID_MODES:
        raise MekoError(f"unknown Meko mode {choice!r}; expected one of {VALID_MODES}")
    if choice == "auto":
        return "mcp" if api_key else "mock"
    return choice


class MekoClient:
    """Thin client for the Meko shared-context layer.

    In ``mock`` mode every call hits a local in-memory store and returns records
    flagged ``mock=True``.  In ``mcp``/``rest`` mode calls go to Meko over JSON-RPC
    2.0 streamable HTTP (MCP) or the REST API, and failures raise :class:`MekoError`.
    """

    def __init__(self, *, mode: str | None = None, api_key: str | None = None,
                 datapack_id: str | None = None, mcp_url: str | None = None,
                 rest_base: str | None = None, timeout: float = 30.0,
                 user_agent: str = DEFAULT_USER_AGENT,
                 bearer_token: str | None = None) -> None:
        # bearer_token lets a host inject a short-lived/exchanged token
        # (e.g. from a secret manager) without exposing the raw API key.
        self.bearer_token = (bearer_token or "").strip()
        self.api_key = (api_key or os.getenv("MEKO_API_KEY") or "").strip()
        self.datapack_id = (datapack_id or os.getenv("MEKO_DATAPACK_ID") or "").strip()
        self.mcp_url = (mcp_url or os.getenv("MEKO_MCP_URL") or CLOUD_MCP_URL).strip()
        self.rest_base = (rest_base or os.getenv("MEKO_REST_URL") or REST_BASE_URL).strip()
        self.timeout = float(timeout)
        self.user_agent = user_agent
        self.mode = _resolve_mode(mode, self.api_key or self.bearer_token)
        if self.mode != "mock" and not (self.api_key or self.bearer_token):
            raise MekoError("MEKO_API_KEY is required for mcp/rest modes")
        if (self.mode != "mock" and "mekodata.ai" in self.mcp_url
                and self.api_key and not self.api_key.startswith("mko_tkn_")):
            raise MekoError("Meko Cloud API keys start with 'mko_tkn_' "
                            "(Settings > API Keys in the Meko portal)")
        self._seq = itertools.count(1)
        self._memories: list[Memory] = []
        self._traces: list[Trace] = []
        self._knowledge: list[dict[str, Any]] = []
        self._artifacts: dict[str, str] = {}
        self._artifact_hashes: dict[str, str] = {}
        self._rpc_id = 0
        self._session_id: str | None = None
        self._session_ready = False
        self._conversation_id: str | None = None

    def __repr__(self) -> str:
        return (f"MekoClient(mode={self.mode!r}, datapack_id={self.datapack_id or None!r}, "
                f"mcp_url={self.mcp_url!r})")

    # ------------------------------------------------------------------ MCP
    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": self.user_agent,
            "Authorization": f"Bearer {self.bearer_token or self.api_key}",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _parse_body(self, body: str, content_type: str) -> dict[str, Any]:
        stripped = body.lstrip()
        if "text/event-stream" in content_type or stripped.startswith(("event:", "data:")):
            messages: list[dict[str, Any]] = []
            for line in body.splitlines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                try:
                    parsed = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    messages.append(parsed)
            for msg in messages:
                if "result" in msg or "error" in msg:
                    return msg
            if messages:
                return messages[-1]
            raise MekoError("MCP SSE response contained no JSON payload", payload=body[:300])
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MekoError(f"MCP returned non-JSON body: {body[:200]}", payload=body[:500]) from exc
        if not isinstance(parsed, dict):
            raise MekoError("MCP returned a non-object JSON-RPC message", payload=parsed)
        return parsed

    def _rpc(self, method: str, params: dict[str, Any] | None = None, *,
             notification: bool = False) -> dict[str, Any]:
        """Send one JSON-RPC 2.0 request (or notification) over streamable HTTP."""
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            self._rpc_id += 1
            payload["id"] = self._rpc_id
        request = urllib.request.Request(
            self.mcp_url, data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self._session_id = session
                content_type = (response.headers.get("Content-Type") or "").lower()
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise MekoError(f"MCP HTTP {exc.code} for {method}: {raw[:300] or exc.reason}",
                            status=exc.code, payload=raw) from exc
        except urllib.error.URLError as exc:
            raise MekoError(f"MCP transport error for {self.mcp_url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise MekoError(f"MCP request {method} timed out after {self.timeout}s") from exc
        if notification:
            return {}
        if not body.strip():
            raise MekoError(f"MCP returned an empty body for {method}")
        message = self._parse_body(body, content_type)
        error = message.get("error")
        if error:
            detail = error.get("message", error) if isinstance(error, dict) else error
            raise MekoError(f"MCP error for {method}: {detail}",
                            code=error.get("code") if isinstance(error, dict) else None,
                            payload=error)
        return message

    def _ensure_session(self) -> None:
        """Perform the MCP ``initialize`` handshake once per client instance."""
        if self._session_ready:
            return
        self._rpc("initialize", {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "show-your-work", "version": "1.0.0"},
        })
        self._session_ready = True
        try:
            self._rpc("notifications/initialized", {}, notification=True)
        except MekoError:
            pass  # notifications are best-effort

    # Tools whose live schema requires conversation_id (verified against
    # https://mcp.mekodata.ai/mcp tools/list, Meko MCP 3.2.4).
    _NEEDS_CONVERSATION = {
        "memory_add", "memory_search", "memory_get_all", "memory_get_by_id",
        "memory_update", "memory_delete_by_id", "memory_delete_all",
        "memory_promote", "context_search", "knowledgebase_search",
        "knowledgebase_upload_document", "knowledgebase_document_status",
        "knowledgebase_delete_document", "artifact_put", "artifact_get",
        "conversation_add_message", "conversation_get", "conversation_list",
        "conversation_update", "conversation_delete", "track_token_usage",
    }

    def _session_conversation(self) -> str:
        """Create (once) the session conversation Meko requires for nesting."""
        if self._conversation_id:
            return self._conversation_id
        created = _as_dict(self._call_tool("conversation_create", {
            "title": "show-your-work session",
            "agent_id": "show-your-work",
            "metadata": json.dumps({"type": "session", "source": "show-your-work"}),
        }))
        if isinstance(created.get("data"), dict):
            created = created["data"]
        cid = str(created.get("id") or created.get("conversation_id") or "")
        if not cid:
            raise MekoError("conversation_create returned no conversation id")
        self._conversation_id = cid
        return cid

    def _call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Invoke an MCP tool and return its decoded payload."""
        self._ensure_session()
        args = {k: v for k, v in (arguments or {}).items() if v is not None}
        if self.datapack_id and "datapack_id" not in args:
            args["datapack_id"] = self.datapack_id
        if name in self._NEEDS_CONVERSATION and "conversation_id" not in args:
            args["conversation_id"] = self._session_conversation()
        message = self._rpc("tools/call", {"name": name, "arguments": args})
        result = message.get("result") or {}
        if not isinstance(result, dict):
            raise MekoError(f"MCP tool {name} returned a malformed result", payload=result)
        if result.get("isError"):
            raise MekoError(f"MCP tool {name} failed: {json.dumps(result.get('content'))[:300]}",
                            payload=result)
        payload = _mcp_payload(result)
        if isinstance(payload, dict) and (payload.get("error")
                                          or payload.get("free_tier_limit_reached")):
            err = payload.get("error")
            detail = err.get("message", err) if isinstance(err, dict) else err
            raise MekoError(f"MCP tool {name} failed: {detail or 'free_tier_limit_reached'}"
                            + (f" (metric={payload['metric_name']})"
                               if payload.get("metric_name") else ""),
                            code=(err.get("code") if isinstance(err, dict) else None)
                            or ("free_tier_limit_reached"
                                if payload.get("free_tier_limit_reached") else None),
                            payload=payload)
        return payload

    # ----------------------------------------------------------------- REST
    def _rest(self, method, path, payload=None, *, params=None, auth=True):
        """Perform a REST request and decode JSON."""
        if auth and not (self.api_key or self.bearer_token):
            raise MekoError("API key required for authenticated request", code="MISSING_API_KEY")
        base = str(self.rest_base).rstrip("/")
        clean_path = str(path).lstrip("/")
        url = f"{base}/{clean_path}" if clean_path else base
        if params:
            parts = []
            for key, value in params.items():
                if value is None:
                    continue
                parts.append(
                    f"{urllib.parse.quote(str(key), safe='')}="
                    f"{urllib.parse.quote(str(value), safe='')}"
                )
            if parts:
                url += "?" + "&".join(parts)
        headers = {"Accept": "application/json", "User-Agent": self.user_agent}
        if auth:
            headers["Authorization"] = f"Bearer {self.bearer_token or self.api_key}"
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=str(method).upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            errcode = "HTTP_ERROR"
            msg = str(getattr(exc, "reason", "") or exc)
            try:
                parsed = json.loads(raw) if raw else None
                if isinstance(parsed, dict):
                    err_obj = parsed.get("error")
                    if isinstance(err_obj, dict):
                        errcode = str(err_obj.get("code") or errcode)
                        msg = str(err_obj.get("message") or msg)
                    else:
                        if parsed.get("code"):
                            errcode = str(parsed.get("code"))
                        if isinstance(err_obj, str) and err_obj:
                            msg = err_obj
                        elif parsed.get("message"):
                            msg = str(parsed.get("message"))
            except Exception:
                pass
            retry_after = None
            try:
                header_value = exc.headers.get("Retry-After") if exc.headers else None
                if header_value is not None:
                    retry_after = int(str(header_value).strip())
            except Exception:
                retry_after = None
            err = MekoError(
                f"REST HTTP {exc.code} {errcode}: {msg}",
                code=errcode,
                status=exc.code,
                payload=raw,
            )
            err.retry_after = retry_after
            raise err
        except urllib.error.URLError as exc:
            raise MekoError(f"REST request failed: {exc.reason}") from exc
        except TimeoutError as exc:
            raise MekoError(f"REST request timed out: {exc}") from exc
        if not raw:
            return {}
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        try:
            return json.loads(text)
        except Exception as exc:
            raise MekoError(f"REST invalid JSON: {exc}", payload=text) from exc

    def list_datapacks(self, limit=100):
        """List datapacks normalized to id/name fields."""
        if self.mode == "mock":
            return [{"id": self.datapack_id or "mock-datapack", "name": "mock-datapack", "mock": True}]
        payload = self._rest("GET", "datapacks", params={"limit": int(limit)})
        data = self._unwrap_data(payload)
        if isinstance(data, dict):
            items = data.get("items") or []
        elif isinstance(data, list):
            items = data
        else:
            items = _items(payload)
        result = []
        for item in items:
            d = dict(_as_dict(item))
            d["id"] = str(d.get("datapack_id") or d.get("id") or "")
            d["name"] = str(d.get("datapack_name") or d.get("name") or "")
            result.append(d)
        return result

    def create_datapack(self, name, description=""):
        """Create a datapack and normalize its identifiers."""
        clean_name = name.strip()
        if not 3 <= len(clean_name) <= 60:
            raise MekoError("Datapack name must be 3-60 characters", code="INVALID_NAME")
        if self.mode == "mock":
            return {
                "id": f"mock-dp-{next(self._seq)}",
                "name": clean_name,
                "description": description,
                "mock": True,
            }
        payload = self._rest(
            "POST",
            "datapacks",
            payload={"name": clean_name, "description": description},
        )
        data = self._unwrap_data(payload)
        d = dict(_as_dict(data))
        d["id"] = str(d.get("datapack_id") or d.get("id") or "")
        d["name"] = str(d.get("name") or d.get("datapack_name") or clean_name)
        d["datapack_id"] = str(d.get("datapack_id") or d["id"])
        return d

    def health_check(self):
        """Check API health or return mock status."""
        if self.mode == "mock":
            return {"status": "mock", "mock": True}
        return self._rest("GET", "health", auth=False)

    @staticmethod
    def _unwrap_data(payload):
        """Return the payload data container when present."""
        if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
            return payload["data"]
        return payload

    def ensure_datapack(self, name="show-your-work", description=""):
        """Ensure a datapack exists and return its id."""
        if self.datapack_id:
            return self.datapack_id
        if self.mode == "mock":
            self.datapack_id = f"mock-dp-{next(self._seq)}"
            return self.datapack_id
        for dp in self.list_datapacks():
            if dp.get("name") == name and dp.get("id"):
                self.datapack_id = str(dp["id"])
                return self.datapack_id
        created = self.create_datapack(name, description=description)
        created_id = str(created.get("id") or created.get("datapack_id") or "")
        if not created_id:
            raise MekoError("Datapack creation returned no id", code="DATAPACK_ID_MISSING")
        self.datapack_id = created_id
        return self.datapack_id


    # -------------------------------------------------------------- memories
    def add_memory(self, text, tags=None, agent="unknown"):
        """Add a memory and return it."""
        if isinstance(tags, dict):
            text = f"{text}: {json.dumps(tags, sort_keys=True, default=str)}"
            tags = []
        if isinstance(tags, str):
            tags = [tags]
        tag_list = [str(t) for t in (tags or [])]
        if self.mode == "mock":
            mem = Memory(
                id=f"mock-mem-{next(self._seq)}",
                text=text,
                tags=tag_list,
                agent=agent,
                created_at=_now(),
                mock=True,
            )
            self._memories.append(mem)
            return mem
        payload = self._call_tool(
            "memory_add",
            {
                "text": text,
                "agent_id": agent,
                "metadata": json.dumps({"tags": tag_list, "source": "show-your-work"}),
            },
        )
        data = _as_dict(payload)
        inner = data.get("data") if isinstance(data.get("data"), dict) else data
        return Memory(
            id=str(inner.get("id") or inner.get("memory_id") or ""),
            text=str(inner.get("text") or text),
            tags=tag_list,
            agent=agent,
            created_at=str(inner.get("created_at") or _now()),
            raw=dict(data),
        )

    def search_memory(self, query, limit=10, agent_id="show-your-work"):
        """Search memories by keyword or MCP search."""
        if self.mode == "mock":
            scored = []
            for mem in self._memories:
                hay = f"{mem.text} {' '.join(mem.tags or [])}"
                score = _score(query, hay)
                if score > 0:
                    scored.append((score, mem))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return [replace(mem, score=score, mock=True) for score, mem in scored[:limit]]
        payload = self._call_tool(
            "memory_search",
            {"query": query, "limit": limit, "agent_id": agent_id},
        )
        if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
            payload = payload["data"]
        return [_memory_from_item(item) for item in _items(payload)[:limit]]

    # ---------------------------------------------------------------- traces
    def add_decision_trace(self, trace):
        """Persist a decision trace and return it."""
        if not isinstance(trace, dict):
            raise MekoError("trace must be a dict")
        title = str(trace.get("title") or trace.get("summary") or trace.get("decision") or trace.get("claim") or "decision-trace")[:200]
        blob = json.dumps(trace, sort_keys=True, default=str)
        if self.mode == "mock":
            rec = Trace(
                trace=dict(trace),
                id=f"mock-trace-{next(self._seq)}",
                title=title,
                created_at=_now(),
                mock=True,
            )
            self._traces.append(rec)
            return rec
        agent_id = str(trace.get("agent") or trace.get("role") or "show-your-work")
        created = _as_dict(
            self._call_tool(
                "conversation_create",
                {
                    "title": title,
                    "agent_id": agent_id,
                    "session_id": str(trace["id"]) if trace.get("id") else None,
                    "metadata": json.dumps({"type": "decision_trace", "source": "show-your-work"}),
                },
            )
        )
        if isinstance(created.get("data"), dict):
            created = created["data"]
        conversation_id = str(created.get("id") or created.get("conversation_id") or "")
        if not conversation_id:
            raise MekoError("conversation_create returned no conversation id")
        added = _as_dict(
            self._call_tool(
                "conversation_add_message",
                {
                    "conversation_id": conversation_id,
                    "input": str(trace.get("claim") or title),
                    "output": blob,
                    "reasoning": str(trace.get("reasoning") or trace.get("claim") or title),
                    "plan": [str(trace["action"])] if trace.get("action") else None,
                    "agent_id": agent_id,
                    "seed": str(trace["id"]) if trace.get("id") else None,
                    "metadata": json.dumps({
                        "type": "decision_trace",
                        "tags": _listify(trace.get("tags")),
                    }),
                },
            )
        )
        if isinstance(added.get("data"), dict):
            added = added["data"]
        message_id = str(added.get("id") or added.get("message_id") or "")
        rec = Trace(
            trace=dict(trace),
            id=message_id or conversation_id,
            title=title,
            created_at=str(created.get("created_at") or added.get("created_at") or _now()),
            raw={"conversation_id": conversation_id, "message": added},
        )
        self._traces.append(rec)
        return rec

    def search_traces(self, query, limit=10):
        """Search local traces first, then context_search."""
        scored = []
        for rec in self._traces:
            blob = json.dumps(rec.trace, sort_keys=True, default=str)
            score = _score(query, f"{rec.title} {blob}")
            if score > 0:
                scored.append((score, rec))
        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return [replace(rec, score=score) for score, rec in scored[:limit]]
        payload = self._call_tool(
            "context_search",
            {"query": query, "limit": limit, "agent_id": "show-your-work"},
        )
        if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
            payload = payload["data"]
        out = []
        for raw_item in _items(payload)[:limit]:
            item = _as_dict(raw_item)
            inner = item.get("trace") if isinstance(item.get("trace"), dict) else item
            if not isinstance(inner, dict):
                inner = {}
            out.append(
                Trace(
                    trace=dict(inner),
                    id=str(item.get("id") or item.get("trace_id") or inner.get("id") or inner.get("trace_id") or ""),
                    title=str(item.get("title") or inner.get("title") or inner.get("summary") or inner.get("claim") or ""),
                    created_at=str(item.get("created_at") or inner.get("created_at") or _now()),
                    raw=dict(item),
                )
            )
        return out

    # ------------------------------------------------------------- knowledge
    def _post_multipart(self, url, fields, filename, data):
        """POST multipart/form-data without Authorization."""
        import uuid
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError
        boundary = "----MekoBoundary" + uuid.uuid4().hex
        parts = []
        for k, v in (fields or {}).items():
            parts.append(("--" + boundary + "\r\n").encode())
            parts.append(('Content-Disposition: form-data; name="' + str(k) + '"\r\n\r\n').encode())
            parts.append(str(v).encode("utf-8") + b"\r\n")
        parts.append(("--" + boundary + "\r\n").encode())
        parts.append(('Content-Disposition: form-data; name="file"; filename="' + str(filename) + '"\r\n').encode())
        parts.append(b"Content-Type: application/octet-stream\r\n\r\n")
        parts.append(data)
        parts.append(b"\r\n")
        parts.append(("--" + boundary + "--\r\n").encode())
        body = b"".join(parts)
        req = Request(url, data=body, method="POST")
        req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
        req.add_header("User-Agent", self.user_agent)
        try:
            resp = urlopen(req, timeout=self.timeout)
            return resp.read().decode("utf-8", "replace")
        except HTTPError as e:
            raise MekoError("multipart upload failed: HTTP %s" % e.code, status=e.code)
        except URLError as e:
            raise MekoError("multipart upload failed: %s" % e, status=getattr(e, "code", None))

    def upload_knowledge(self, name, content):
        """Upload knowledge document, mocked locally in mock mode."""
        import re as _re, hashlib, base64
        if self.mode == "mock":
            kid = "mock-kb-%d" % (len(self._knowledge) + 1)
            rec = {"id": kid, "name": name, "content": content, "created_at": self._now(), "mock": True}
            self._knowledge.append(rec)
            return rec
        filename = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "knowledge"
        accepted = (".pdf", ".txt", ".text", ".md", ".json", ".csv", ".xml", ".html", ".htm")
        if not any(filename.lower().endswith(ext) for ext in accepted):
            filename += ".md"
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        digest = hashlib.sha256(raw).hexdigest()
        payload = self._call_tool("knowledgebase_upload_document", {
            "filename": filename,
            "size": len(raw),
            "content_hash": digest,
            "content_head_base64": base64.b64encode(raw[:3072]).decode(),
        })
        data = self._unwrap_data(_as_dict(payload))
        if not isinstance(data, dict):
            data = {}
        if data.get("already_uploaded"):
            return {"id": str(data.get("key") or ""), "name": name, "filename": filename,
                    "already_uploaded": True, "status_url": data.get("status_url"),
                    "mock": False, "raw": data}
        url = data.get("url")
        if not url:
            raise MekoError("knowledgebase_upload_document returned no upload url", payload=data)
        self._post_multipart(url, data.get("fields") or {}, filename, raw)
        return {"id": str(data.get("key") or ""), "name": name, "filename": filename,
                "already_uploaded": False, "status_url": data.get("status_url"),
                "mock": False, "raw": data}

    def search_knowledge(self, query, limit=10, agent_id="show-your-work"):
        """Search knowledge base with mock scoring or remote call."""
        if self.mode == "mock":
            scored = []
            for rec in self._knowledge:
                text = (rec.get("content") or "") + " " + (rec.get("name") or "")
                s = _score(query, text) or 0
                if s > 0:
                    item = dict(rec)
                    item["score"] = s
                    item["mock"] = True
                    scored.append(item)
            scored.sort(key=lambda x: x.get("score", 0), reverse=True)
            return scored[:limit]
        payload = self._call_tool("knowledgebase_search", {
            "query": query, "agent_id": agent_id, "limit": limit})
        data = self._unwrap_data(_as_dict(payload))
        out = []
        for it in _items(data):
            d = _as_dict(it)
            d.setdefault("mock", False)
            out.append(d)
        return out[:limit]

    # ------------------------------------------------------------- artifacts
    def store_artifact(self, name, content, content_type="text/plain"):
        """Store artifact in mock, REST, or MCP mode."""
        import hashlib, base64
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        digest = hashlib.sha256(raw).hexdigest()
        self._artifacts[name] = content if isinstance(content, str) else raw.decode("utf-8", "replace")
        self._artifact_hashes[name] = digest
        if self.mode == "mock":
            return {"id": "mock-art-%d" % len(self._artifacts), "name": name, "size": len(raw),
                    "content_hash": digest, "mock": True}
        b64 = base64.b64encode(raw).decode()
        if self.mode == "rest":
            if not self.datapack_id:
                raise MekoError("datapack_id required to store artifact")
            payload = self._rest("POST", "datapacks/%s/artifacts" % self.datapack_id, {
                "filename": name, "content_type": content_type, "content_base64": b64})
            data = self._unwrap_data(_as_dict(payload))
            if not isinstance(data, dict):
                data = {}
            h = data.get("content_hash") or digest
            self._artifact_hashes[name] = h
            return {"id": data.get("artifact_id") or data.get("id") or "", "name": name,
                    "size": data.get("size_bytes") or len(raw), "content_hash": h,
                    "mock": False, "raw": data}
        payload = self._call_tool("artifact_put", {
            "filename": name, "content_base64": b64, "content_type": content_type,
            "agent_id": "show-your-work"})
        data = self._unwrap_data(_as_dict(payload))
        if not isinstance(data, dict):
            data = {}
        h = data.get("content_hash") or digest
        self._artifact_hashes[name] = h
        return {"id": data.get("artifact_id") or data.get("id") or "", "name": name,
                "size": data.get("size_bytes") or len(raw), "content_hash": h,
                "mock": False, "raw": data}

    def get_artifact(self, name):
        """Retrieve artifact content from cache or remote."""
        import re as _re, base64
        if name in self._artifacts:
            return self._artifacts[name]
        for known_name, known_hash in self._artifact_hashes.items():
            if known_hash == name and known_name in self._artifacts:
                return self._artifacts[known_name]
        h = self._artifact_hashes.get(name)
        if not h and re.fullmatch(r"[0-9a-fA-F]{64}", str(name)):
            h = name
        if not h:
            return None
        if self.mode == "rest":
            if not self.datapack_id:
                raise MekoError("datapack_id required to get artifact")
            payload = self._rest("GET", "datapacks/%s/artifacts/%s" % (self.datapack_id, h))
        elif self.mode == "mcp":
            payload = self._call_tool("artifact_get", {
                "content_hash": h, "agent_id": "show-your-work"})
        else:
            return None
        data = self._unwrap_data(_as_dict(payload))
        if not isinstance(data, dict):
            data = {}
        b64 = data.get("content_base64") or data.get("content_base64_large")
        if b64:
            try:
                text = base64.b64decode(b64).decode("utf-8", "replace")
            except Exception:
                return None
            self._artifacts[name] = text
            return text
        for k in ("text", "content"):
            if isinstance(data.get(k), str):
                self._artifacts[name] = data[k]
                return data[k]
        return None

    # --------------------------------------------------------- context search
    def context_search(self, query, limit=10, agent_id="show-your-work"):
        """Search memories, traces, knowledge, and artifacts."""
        if self.mode == "mock":
            hits = []
            def add(kind, items, textf):
                for it in items:
                    d = dict(vars(it)) if hasattr(it, "__dict__") and not isinstance(it, dict) else _as_dict(it)
                    if "trace" in d and isinstance(d["trace"], dict):
                        d["text"] = f"{d.get('title','')} {json.dumps(d['trace'], default=str)}"
                    d.pop("raw", None)
                    s = _score(query, textf(d)) or 0
                    if s > 0:
                        h = dict(d)
                        h["kind"] = kind
                        h["score"] = s
                        h["mock"] = True
                        hits.append(h)
            mem = getattr(self, "_memories", None) or getattr(self, "_memory", None) or []
            tr = getattr(self, "_traces", None) or []
            add("memory", mem, lambda d: str(d.get("content") or d.get("text") or d.get("memory") or ""))
            add("trace", tr, lambda d: str(d.get("content") or d.get("text") or d.get("input") or ""))
            add("knowledge", self._knowledge, lambda d: str(d.get("content") or d.get("name") or ""))
            add("artifact", [{"name": k, "content": v} for k, v in self._artifacts.items()],
                lambda d: str(d.get("content") or d.get("name") or ""))
            hits.sort(key=lambda x: x.get("score", 0), reverse=True)
            return hits[:limit]
        payload = self._call_tool("context_search", {
            "query": query, "limit": limit, "agent_id": agent_id})
        data = self._unwrap_data(_as_dict(payload))
        out = []
        if isinstance(data, dict):
            for kind, key in (("memory", "memory"), ("knowledge", "knowledge_base"),
                              ("conversation", "conversation")):
                bucket = data.get(key)
                if isinstance(bucket, dict):
                    items = bucket.get("hits") or bucket.get("results") or []
                elif isinstance(bucket, list):
                    items = bucket
                else:
                    items = []
                for it in items or []:
                    d = _as_dict(it)
                    d["kind"] = kind
                    d.setdefault("mock", False)
                    out.append(d)
        if not out:
            for it in _items(data):
                d = _as_dict(it)
                d.setdefault("mock", False)
                out.append(d)
        return out[:limit]
