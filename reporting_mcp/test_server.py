import os
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import jwt
import pymysql
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from .identity import Identity
from .reports import REPORTS, Reports
from .server import create_server


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.identity = Identity(
            *(str(uuid4()) for _ in range(4)),
            resource="https://reports.example.org/mcp",
        )

    def sign(self, **overrides):
        now = int(time.time())
        payload = {
            "ver": "2.0",
            "aud": self.identity.api_id,
            "iss": f"{self.identity.authority}/v2.0",
            "tid": self.identity.tenant_id,
            "oid": self.identity.user_id,
            "azp": self.identity.client_id,
            "scp": "Reports.Read",
            "iat": now,
            "nbf": now,
            "exp": now + 60,
        }
        payload.update(overrides)
        return jwt.encode(payload, self.key, algorithm="RS256", headers={"kid": "test"})

    def setUp(self):
        self.reports = Reports("/unused")
        self.connect = self.enterContext(patch("pymysql.connect"))
        self.connection = self.connect.return_value.__enter__.return_value
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.enterContext(
            patch.object(
                jwt.PyJWKClient,
                "get_signing_key",
                return_value=Mock(key=self.key.public_key()),
            )
        )
        app = create_server(self.identity, self.reports).streamable_http_app()
        self.client = self.enterContext(
            TestClient(
                app,
                base_url="http://127.0.0.1:8765",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer " + self.sign(),
                },
            )
        )

    def rpc(self, method, params=None):
        response = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def call_report(self, name="erp_queue", **arguments):
        return self.rpc("tools/call", {"name": name, "arguments": arguments})

    def test_no_anonymous_access_and_discovery(self):
        del self.client.headers["Authorization"]
        response = self.client.post("/mcp")
        self.assertEqual(response.status_code, 401)
        path = "/.well-known/oauth-protected-resource/mcp"
        self.assertIn(path, response.headers["WWW-Authenticate"])
        metadata = self.client.get(path).json()
        self.assertEqual(metadata["resource"], self.identity.resource)
        self.assertEqual(metadata["scopes_supported"], [self.identity.scope])
        self.assertEqual(
            metadata["authorization_servers"],
            [f"{self.identity.authority}/oauth21/2026-08"],
        )
        self.connect.assert_not_called()

    def test_wrong_identity_scope_or_signature_is_denied(self):
        tokens = [
            self.sign(**{claim: str(uuid4())})
            for claim in ("tid", "iss", "aud", "oid", "azp", "ver")
        ]
        tokens.extend(
            [
                self.sign(exp=1),
                self.sign(nbf=int(time.time()) + 600),
                self.sign(scp="Reports.ReadWrite"),
                self.sign(scp=None),
                self.sign().rsplit(".", 1)[0] + ".invalid",
                "invalid",
            ]
        )
        for token in tokens:
            response = self.client.post(
                "/mcp", headers={"Authorization": "Bearer " + token}
            )
            self.assertEqual(response.status_code, 401)
        self.connect.assert_not_called()

    def test_handshake_and_access_to_cached_results(self):
        handshake = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        )
        self.assertIn("tools", handshake["capabilities"])
        self.cursor.fetchall.return_value = [
            dict.fromkeys(REPORTS["erp_queue"].columns, 1)
        ]
        self.assertFalse(self.call_report()["isError"])
        response = self.client.post(
            "/mcp",
            headers={"Authorization": "Bearer " + self.sign(oid=str(uuid4()))},
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "erp_queue"},
            },
        )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("structuredContent", response.text)
        self.assertEqual(self.connect.call_count, 1)

    def test_catalog_and_reports(self):
        result = self.rpc("tools/list")
        self.assertEqual(
            {tool["name"] for tool in result["tools"]},
            {"commission_overview", "sync_overview", "erp_queue"},
        )
        for tool in result["tools"]:
            self.assertEqual(
                tool["securitySchemes"],
                [{"type": "oauth2", "scopes": [self.identity.scope]}],
            )
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertFalse(tool["inputSchema"]["properties"])
            name = tool["name"]
            columns = REPORTS[name].columns
            self.cursor.fetchall.return_value = [dict.fromkeys(columns, 3)]
            result = self.call_report(name)
            self.assertFalse(result["isError"])
            self.assertEqual(
                result["structuredContent"], dict.fromkeys(columns.values(), 3)
            )
            self.assertEqual(
                self.cursor.execute.call_args_list[-2].args,
                ("START TRANSACTION READ ONLY",),
            )
            self.assertEqual(
                self.cursor.execute.call_args.args,
                (f"SELECT {', '.join(columns)} FROM {name} LIMIT 2",),
            )
        self.assertEqual(self.connection.rollback.call_count, 3)
        self.assertEqual(self.connect.call_args.kwargs["user"], "datlaeuft_mcp")
        self.assertEqual(self.connect.call_args.kwargs["database"], "datlaeuft_mcp")
        self.connection.commit.assert_not_called()

    def test_no_arbitrary_queries_or_additional_arguments(self):
        for result in (
            self.call_report("execute_sql"),
            self.call_report(sql="SELECT 1"),
            self.call_report(filter="test"),
        ):
            self.assertTrue(result["isError"])
        self.connect.assert_not_called()

    def test_errors_and_non_numeric_results_are_not_disclosed(self):
        row = dict.fromkeys(REPORTS["erp_queue"].columns, 0)
        self.cursor.fetchall.side_effect = [
            pymysql.OperationalError(2000, "VERTRAULICH"),
            [{**row, "pending_count": "VERTRAULICH"}],
            [{**row, "other": 1}],
            [row, row],
            [],
        ]
        with self.assertLogs("datlaeuft.reports", level="ERROR") as logs:
            for _ in range(5):
                result = self.call_report()
                self.assertTrue(result["isError"])
                self.assertNotIn("VERTRAULICH", str(result))
        self.assertNotIn("VERTRAULICH", str(logs.output))

    def test_parallel_reads_are_rejected_and_reports_expire(self):
        with self.reports.lock:
            self.assertTrue(self.call_report()["isError"])
        self.connect.assert_not_called()
        self.cursor.fetchall.return_value = [
            dict.fromkeys(REPORTS["erp_queue"].columns, 0)
        ]
        self.assertFalse(self.call_report()["isError"])
        self.assertFalse(self.call_report()["isError"])
        self.assertEqual(self.connect.call_count, 1)
        timestamp, result = self.reports.cache["erp_queue"]
        self.reports.cache["erp_queue"] = (timestamp - 31, result)
        self.assertFalse(self.call_report()["isError"])
        self.assertEqual(self.connect.call_count, 2)

    def test_requires_an_explicit_account(self):
        settings = {
            "MCP_RESOURCE_URL": self.identity.resource,
            "MCP_TENANT_ID": self.identity.tenant_id,
            "MCP_API_ID": self.identity.api_id,
            "MCP_CLIENT_ID": self.identity.client_id,
        }
        with patch.dict(os.environ, settings, clear=True):
            with self.assertRaises(KeyError):
                Identity.from_environment()
            os.environ["MCP_USER_ID"] = self.identity.user_id
            self.assertEqual(Identity.from_environment(), self.identity)
            os.environ["MCP_RESOURCE_URL"] = "http://reports.example.org/mcp"
            with self.assertRaises(ValueError):
                Identity.from_environment()
