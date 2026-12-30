import io
import json
import os
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

from src.meko_client import MekoClient, MekoError
from src.audit import Auditor, TraceLog, Role


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self._body = body.encode() if isinstance(body, str) else body
        self.status = status
        self.code = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_fake_mcp(captured, tool_results):
    def fake(request, timeout=None):
        data = request.data
        try:
            body = json.loads(data) if data is not None else {}
        except Exception:
            captured.append((request.full_url, dict(request.headers), data))
            return FakeResponse("")

        captured.append((request.full_url, dict(request.headers), body))
        method = body.get("method")

        if method == "initialize":
            return FakeResponse(
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"protocolVersion": "2025-03-26"},
                }),
                headers={"Mcp-Session-Id": "sess-1"},
            )

        if method == "notifications/initialized":
            return FakeResponse("{}")

        if method == "tools/call":
            name = body["params"]["name"]
            result = tool_results.get(name, {"id": "conv-session"} if name == "conversation_create" else {})
            return FakeResponse(json.dumps({
                "jsonrpc": "2.0",
                "id": body.get("id"),
                "result": {
                    "structuredContent": result,
                    "content": [{"type": "text", "text": json.dumps(result)}],
                },
            }))

        return FakeResponse(json.dumps({
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {},
        }))

    return fake


def _tool_calls(captured):
    calls = []
    for _, _, body in captured:
        if isinstance(body, dict) and body.get("method") == "tools/call":
            params = body.get("params", {})
            calls.append((params.get("name"), params.get("arguments", {})))
    return calls


def _auth_values(headers):
    return [v for k, v in headers.items() if k.lower() == "authorization"]


class TestMekoClient(unittest.TestCase):
    def test_mock_add_memory_dict_value_roundtrip(self):
        client = MekoClient(mode="mock")
        client.add_memory("exp:EXP-001", {"pattern": "unverified numbers"})
        hits = client.search_memory("unverified")
        self.assertIn("unverified numbers", hits[0].text)

    def test_mock_ensure_and_artifact_hash(self):
        client = MekoClient(mode="mock")
        dp_id = client.ensure_datapack("pack")
        self.assertTrue(dp_id)
        self.assertEqual(client.datapack_id, dp_id)
        stored = client.store_artifact("hello.txt", "hello artifact")
        content_hash = stored["content_hash"]
        self.assertEqual(len(content_hash), 64)
        self.assertEqual(client.get_artifact(content_hash), "hello artifact")

    def test_mcp_memory_add_arguments(self):
        captured = []
        tools = {"memory_add": {"id": "mem1"}}
        client = MekoClient(
            mode="mcp",
            api_key="mko_tkn_test",
            datapack_id="dp1",
        )
        with patch("src.meko_client.urllib.request.urlopen", make_fake_mcp(captured, tools)):
            client.add_memory("budget fixed", tags=["constraint"], agent="boss")

        name, args = _tool_calls(captured)[-1]
        self.assertEqual(name, "memory_add")
        self.assertEqual(args.get("agent_id"), "boss")
        self.assertEqual(json.loads(args["metadata"]).get("tags"), ["constraint"])
        self.assertTrue(args.get("conversation_id"))
        self.assertNotIn("tags", args)
        self.assertNotIn("agent", args)
        self.assertEqual(args.get("datapack_id"), "dp1")
        self.assertIn("Bearer mko_tkn_test", _auth_values(captured[-1][1]))

    def test_mcp_decision_trace_arguments(self):
        captured = []
        tools = {
            "conversation_create": {"id": "conv1"},
            "conversation_add_message": {"id": "msg1"},
        }
        client = MekoClient(
            mode="mcp",
            api_key="mko_tkn_test",
            datapack_id="dp1",
        )
        with patch("src.meko_client.urllib.request.urlopen", make_fake_mcp(captured, tools)):
            client.add_decision_trace({
                "id": "t1",
                "agent": "executor",
                "action": "submit",
                "claim": "revenue grew",
            })

        by_name = {name: args for name, args in _tool_calls(captured)}
        self.assertEqual(by_name["conversation_create"].get("session_id"), "t1")
        args = by_name["conversation_add_message"]
        for key in ("input", "output", "agent_id", "seed"):
            self.assertIn(key, args)
        self.assertNotIn("role", args)
        self.assertNotIn("content", args)

    def test_mcp_artifact_put_and_get(self):
        captured = []
        tools = {
            "artifact_put": {"content_hash": "a" * 64},
            "artifact_get": {"content_base64": "aGVsbG8="},
        }
        client = MekoClient(
            mode="mcp",
            api_key="mko_tkn_test",
            datapack_id="dp1",
        )
        with patch("src.meko_client.urllib.request.urlopen", make_fake_mcp(captured, tools)):
            stored = client.store_artifact("hello.txt", "hello")
            content_hash = stored["content_hash"]
            self.assertEqual(content_hash, "a" * 64)
            client._artifacts.clear()
            got = client.get_artifact(content_hash)

        self.assertEqual(got, "hello")
        put_args = [args for name, args in _tool_calls(captured) if name == "artifact_put"][-1]
        self.assertEqual(put_args.get("content_base64"), "aGVsbG8=")

    def test_mcp_knowledge_upload_multipart_no_auth(self):
        captured = []
        tools = {
            "knowledgebase_upload_document": {
                "url": "https://storage.example/upload",
                "fields": {"key": "abc", "policy": "p"},
                "key": "doc-key",
                "status_url": "https://api.example/status",
            }
        }
        client = MekoClient(
            mode="mcp",
            api_key="mko_tkn_test",
            datapack_id="dp1",
        )
        with patch("src.meko_client.urllib.request.urlopen", make_fake_mcp(captured, tools)):
            client.upload_knowledge("Audit Rules", "hello knowledge")

        last_url, last_headers, last_body = captured[-1]
        self.assertEqual(last_url, "https://storage.example/upload")
        self.assertFalse(any(k.lower() == "authorization" for k in last_headers))
        self.assertIsInstance(last_body, (bytes, bytearray))
        self.assertIn(b"hello knowledge", last_body)
        self.assertIn(b"Audit-Rules.md", last_body)

        args = [
            a for n, a in _tool_calls(captured)
            if n == "knowledgebase_upload_document"
        ][-1]
        for key in ("size", "content_hash", "content_head_base64"):
            self.assertIn(key, args)

    def test_context_search_buckets(self):
        captured = []
        tools = {
            "context_search": {
                "memory": [{"id": "m1", "text": "x"}],
                "knowledge_base": [{"id": "k1", "text": "y"}],
                "conversation": {"hits": [{"id": "c1", "text": "z"}]},
            }
        }
        client = MekoClient(
            mode="mcp",
            api_key="mko_tkn_test",
            datapack_id="dp1",
        )
        with patch("src.meko_client.urllib.request.urlopen", make_fake_mcp(captured, tools)):
            result = client.context_search("q")

        if isinstance(result, list):
            hits = result
        elif isinstance(result, dict) and "hits" in result:
            hits = result["hits"]
        elif isinstance(result, dict):
            hits = []
            for value in result.values():
                if isinstance(value, list):
                    hits.extend(value)
                elif isinstance(value, dict) and "hits" in value:
                    hits.extend(value["hits"])
        else:
            hits = []

        kinds = {h.get("kind") for h in hits if isinstance(h, dict)}
        self.assertEqual(kinds, {"memory", "knowledge", "conversation"})
        self.assertTrue(all(not h.get("mock", False) for h in hits if isinstance(h, dict)))

    def test_rest_list_and_create_normalize(self):
        posts = []

        def fake(request, timeout=None):
            method = getattr(request, "get_method", lambda: "GET")()
            if method == "POST":
                posts.append(request.full_url)
                return FakeResponse(
                    json.dumps({"data": {"datapack_id": "dp2", "name": "new-pack"}}),
                    status=201,
                )
            return FakeResponse(json.dumps({
                "data": {
                    "items": [{
                        "datapack_id": "dp1",
                        "datapack_name": "show-your-work",
                        "grant": "owner",
                    }],
                    "has_more": False,
                }
            }))

        client = MekoClient(mode="rest", api_key="mko_tkn_test")
        with patch("src.meko_client.urllib.request.urlopen", fake):
            items = client.list_datapacks()
            self.assertEqual(items[0]["id"], "dp1")
            self.assertEqual(items[0]["name"], "show-your-work")

            created = client.create_datapack("new-pack")
            created_id = created["id"] if isinstance(created, dict) else created
            self.assertEqual(created_id, "dp2")

            before = len(posts)
            fresh = MekoClient(mode="rest", api_key="mko_tkn_test")
            self.assertEqual(fresh.ensure_datapack("show-your-work"), "dp1")
            self.assertEqual(len(posts), before)

    def test_rest_error_code_and_retry_after(self):
        def fake(request, timeout=None):
            headers = Message()
            headers["Retry-After"] = "60"
            body = io.BytesIO(json.dumps({
                "data": None,
                "error": {
                    "code": "FREE_TIER_DATAPACK_LIMIT",
                    "message": "limit",
                },
            }).encode())
            raise urllib.error.HTTPError(request.full_url, 402, "err", headers, body)

        client = MekoClient(mode="rest", api_key="mko_tkn_test")
        with patch("src.meko_client.urllib.request.urlopen", fake):
            with self.assertRaises(MekoError) as ctx:
                client.list_datapacks()

        err = ctx.exception
        self.assertEqual(err.code, "FREE_TIER_DATAPACK_LIMIT")
        self.assertEqual(err.status, 402)
        self.assertEqual(int(err.retry_after), 60)

    def test_mode_requires_key_and_prefix(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MekoError):
                MekoClient(mode="mcp", api_key="")
            with self.assertRaises(MekoError):
                MekoClient(mode="mcp", api_key="badkey")

    def test_audit_string_evidence_not_char_split(self):
        client = MekoClient(mode="mock")
        log = TraceLog(client)
        auditor = Auditor(log)
        verdict = auditor.audit_claim(
            "revenue grew 47%",
            "evidence text",
            ["Q3 report"],
        )
        self.assertTrue(verdict.approved)
        trace = log.get(verdict.trace_id)
        self.assertEqual(trace.evidence, ["evidence text"])
        self.assertIsNotNone(Role)

    def test_health_check_rest_no_auth(self):
        captured = []

        def fake(request, timeout=None):
            captured.append((request.full_url, dict(request.headers), request.data))
            return FakeResponse(json.dumps({"status": "ok"}))

        client = MekoClient(mode="rest", api_key="mko_tkn_test")
        with patch("src.meko_client.urllib.request.urlopen", fake):
            result = client.health_check()

        self.assertEqual(result.get("status") if isinstance(result, dict) else result, "ok")
        self.assertFalse(any(k.lower() == "authorization" for k in captured[0][1]))


if __name__ == "__main__":
    unittest.main()
