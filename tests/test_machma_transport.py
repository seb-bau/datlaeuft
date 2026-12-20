import asyncio
import os
import socket
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from starlette.testclient import TestClient

import reporting_mcp.test_server as existing
from machma_mcp.write.worker import Worker
from reporting_mcp.server import create_server


class FakeService:
    def __init__(self, identity):
        self.identity = identity
        self.calls = []

    def run(self, method, payload):
        self.calls.append((method, payload))
        return {"angekommen": True}


class GatewayTests(unittest.TestCase):
    setUpClass = classmethod(existing.ServerTests.setUpClass.__func__)
    sign = existing.ServerTests.sign
    rpc = existing.ServerTests.rpc

    def setUp(self):
        existing.ServerTests.setUp(self)
        self.identity = replace(self.identity, details=True, group_id=str(uuid4()), inspections=True)
        self.service = FakeService(self.identity)
        self.app = create_server(self.identity, self.reports).streamable_http_app()
        self.client = self.enterContext(
            TestClient(
                self.app,
                base_url="http://127.0.0.1:8765",
                headers={"Accept": "application/json, text/event-stream"},
            )
        )
        self.authorize("Reports.Read Details.Read")

    def authorize(self, scope):
        token = self.sign(scp=scope, groups=[self.identity.group_id])
        self.client.headers["Authorization"] = "Bearer " + token

    def test_scopes_and_annotations(self):
        metadata = self.client.get("/.well-known/oauth-protected-resource/mcp").json()
        self.assertEqual(metadata["scopes_supported"], [*self.identity.scopes, self.identity.write_scope])
        tools = {item["name"]: item for item in self.rpc("tools/list")["tools"]}
        self.assertEqual(len(tools), 12)
        for name, tool in tools.items():
            scopes = tool["securitySchemes"][0]["scopes"]
            if name.startswith("inspection_"):
                self.assertIn(self.identity.write_scope, scopes)
            else:
                self.assertTrue(tool["annotations"]["readOnlyHint"])
                self.assertEqual(scopes, self.identity.scopes)
        self.assertTrue(tools["inspection_apply"]["annotations"]["destructiveHint"])
        self.assertFalse(tools["inspection_apply"]["annotations"]["readOnlyHint"])
        with self.assertRaises(ValueError):
            replace(self.identity, group_id=None)
        with self.assertRaises(ValueError):
            replace(self.identity, details=False)

    def test_no_scope_no_transport_and_unknown_arguments(self):
        with patch("machma_mcp.core.gateway.exchange") as send:
            for scope in ("Reports.Read Details.Read", "Reports.Read Details.Read Inspections.WriteOther"):
                self.authorize(scope)
                self.assertTrue(
                    self.rpc("tools/call", {"name": "inspection_actions", "arguments": {}})["isError"]
                )
            self.authorize("Reports.Read Details.Read Inspections.Write")
            response = self.rpc("tools/call", {"name": "inspection_apply", "arguments": {"sql": "test"}})
            self.assertTrue(response["isError"])
            send.assert_not_called()

    def test_http_and_unix_roundtrip(self):
        worker = Worker(self.service, os.getuid())
        self.authorize("Reports.Read Details.Read Inspections.Write")

        async def connect(path, limit):
            local, remote = socket.socketpair()
            reader, writer = await asyncio.open_connection(sock=remote, limit=limit)
            asyncio.create_task(worker.handle(reader, writer))
            return await asyncio.open_connection(sock=local, limit=limit)

        with patch("asyncio.open_unix_connection", connect):
            command = {"action": "job_cancel", "ids": {"job_id": 45}, "fields": {"reason": "Doppelt"}}
            result = self.rpc("tools/call", {"name": "inspection_preview", "arguments": {"command": command}})
            self.assertFalse(result["isError"], result)
            self.assertEqual(result["structuredContent"], {"angekommen": True})
            self.assertEqual(self.service.calls[0][0], "preview")
            self.assertEqual(self.service.calls[0][1]["fields"], command["fields"])
