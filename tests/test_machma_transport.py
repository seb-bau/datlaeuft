import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import unittest
from configparser import ConfigParser
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from starlette.testclient import TestClient

import reporting_mcp.test_server as existing
from machma_mcp.write.worker import Worker
from reporting_mcp.server import create_server


class UnitTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "machma_mcp"
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.instance = self.directory / "instance"
        replacements = {
            "APP_DIR": self.directory,
            "ENV_FILE": self.directory / "test.env",
            "WRITER_USER": "writer",
            "READER_GROUP": "reader",
            "READER_SERVICE": "machma-mcp.service",
            "TUNNEL_CLIENT": sys.executable,
            "PYTHON": sys.executable,
            "PROTOCOL_DIR": self.instance / "safety_inspection_protocols",
            "PHOTO_DIR": self.instance / "commission_photos",
        }
        self.units = []
        for name in ("machma-mcp-write.service", "machma-mcp-write.socket", "machma-mcp-tunnel.service"):
            contents = (source / (name + ".in")).read_text()
            for key, value in replacements.items():
                contents = contents.replace(f"@{key}@", str(value))
            self.assertNotIn("@", contents)
            unit = self.directory / name
            unit.write_text(contents)
            self.units.append(unit)

    def test_instance_mounts(self):
        config = ConfigParser(interpolation=None)
        config.read(self.units[:2])
        service = config["Service"]
        self.assertEqual(service["ProtectSystem"], "strict")
        self.assertEqual(
            set(service["TemporaryFileSystem"].split()),
            {f"{self.instance}:ro", f"{self.instance}/commission_photos:ro"},
        )
        self.assertEqual(
            set(service["BindReadOnlyPaths"].split()),
            {
                str(self.instance / name)
                for name in (
                    "config.py",
                    "safety_inspection_protocols",
                    "commission_photos/safety_inspections",
                )
            },
        )
        for key in ("BindPaths", "ReadWritePaths"):
            self.assertEqual(
                set(service[key].split()),
                {
                    str(self.instance / name)
                    for name in (
                        "safety_inspection_protocols/machma",
                        "commission_photos/safety_commissions",
                        "dms_documents/safety_protocols",
                    )
                },
            )

    def test_tunnel_autostart(self):
        config = ConfigParser(interpolation=None, strict=False)
        config.read(self.units[2])
        self.assertEqual(config["Install"]["WantedBy"], "multi-user.target")
        for key in ("Wants", "After"):
            self.assertIn("network-online.target", config["Unit"][key].split())
            self.assertIn("machma-mcp.service", config["Unit"][key].split())
        service = config["Service"]
        self.assertEqual(service["Restart"], "always")
        self.assertEqual(service["DynamicUser"], "yes")
        self.assertEqual(service["LoadCredential"], "runtime-key:/etc/machma-mcp-tunnel.key")
        self.assertIn("oauth-protected-resource/mcp", service["ExecStartPre"])
        self.assertEqual(
            service["ExecStart"], sys.executable + " run --control-plane.api-key=file:${CREDENTIALS_DIRECTORY}/runtime-key"
        )
        self.assertNotIn("CONTROL_PLANE_API_KEY=", self.units[2].read_text())

    @unittest.skipUnless(shutil.which("systemctl"), "systemctl fehlt")
    def test_tunnel_can_be_enabled_offline(self):
        root = self.directory / "system"
        units = root / "etc/systemd/system"
        units.mkdir(parents=True)
        name = self.units[2].name
        shutil.copy(self.units[2], units / name)
        (units / "multi-user.target").write_text("[Unit]\nDescription=Test\n")
        subprocess.run(["systemctl", "--root", root, "--quiet", "enable", name], check=True)
        link = units / "multi-user.target.wants" / name
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink().name, name)

    @unittest.skipUnless(
        shutil.which("systemd-analyze") and Path("/run/systemd/system").is_dir(), "systemd fehlt"
    )
    def test_systemd_verify(self):
        subprocess.run(
            ["systemd-analyze", "--man=no", "--recursive-errors=no", "verify", *self.units], check=True
        )


class FakeService:
    def __init__(self, identity):
        self.identity = identity
        self.calls = []

    def run(self, method, payload):
        self.calls.append((method, payload))
        if method == "card":
            previews = [{"Eingaben": item["fields"]} for item in payload.get("commands", [payload])]
            return {
                "display": {"Vorschau": previews if len(previews) > 1 else previews[0], "Testlauf": True},
                "control": {
                    "preview_id": "a" * 32,
                    "confirmation": "Nur in der Karte",
                    "expires_at": 2000000000,
                    "test_only": True,
                },
            }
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
        self.assertEqual(
            metadata["scopes_supported"], [*self.identity.scopes, self.identity.write_scope, "offline_access"]
        )
        tools = {item["name"]: item for item in self.rpc("tools/list")["tools"]}
        self.assertEqual(len(tools), 12)
        for name, tool in tools.items():
            scopes = tool["securitySchemes"][0]["scopes"]
            self.assertIn("offline_access", scopes)
            self.assertEqual(tool["_meta"]["securitySchemes"], tool["securitySchemes"])
            if name.startswith("inspection_"):
                self.assertIn(self.identity.write_scope, scopes)
            else:
                self.assertTrue(tool["annotations"]["readOnlyHint"])
                self.assertEqual(scopes, [*self.identity.scopes, "offline_access"])
        self.assertNotIn("inspection_apply", tools)
        decision = tools["inspection_decide"]
        self.assertTrue(decision["annotations"]["destructiveHint"])
        self.assertFalse(decision["annotations"]["readOnlyHint"])
        self.assertEqual(decision["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual(decision["_meta"]["openai/visibility"], "private")
        self.assertIn("app", tools["inspection_page"]["_meta"]["ui"]["visibility"])
        self.assertEqual(
            sum("model" in t["_meta"].get("ui", {}).get("visibility", ["model"]) for t in tools.values()), 11
        )
        with self.assertRaises(ValueError):
            replace(self.identity, group_id=None)

    def test_card_resource_and_csp(self):
        tools = {item["name"]: item for item in self.rpc("tools/list")["tools"]}
        uri = tools["inspection_preview"]["_meta"]["ui"]["resourceUri"]
        self.assertEqual(self.rpc("resources/list")["resources"][0]["uri"], uri)
        (resource,) = self.rpc("resources/read", {"uri": uri})["contents"]
        self.assertEqual(resource["mimeType"], "text/html;profile=mcp-app")
        self.assertEqual(resource["_meta"]["ui"]["csp"], {"connectDomains": [], "resourceDomains": []})
        self.assertIn("Änderung ausführen", resource["text"])
        self.assertIn("Freigabe testen", resource["text"])
        self.assertNotIn("innerHTML", resource["text"])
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
            for arguments in [{}, {"approval": {"preview_id": "a" * 32, "confirmation": "Veraltet"}}]:
                result = self.rpc("tools/call", {"name": "inspection_decide", "arguments": arguments})
                self.assertTrue(result["isError"])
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
            control = result.pop("_meta")["machma/approval"]
            self.assertNotIn(control["preview_id"], json.dumps(result))
            self.assertNotIn(control["confirmation"], json.dumps(result))
            self.assertEqual(result["structuredContent"]["Vorschau"]["Eingaben"], command["fields"])
            self.assertEqual(self.service.calls[0][0], "card")
            self.assertEqual(self.service.calls[0][1]["fields"], command["fields"])
            control.pop("expires_at")
            approval = {**control, "decision": "confirm"}
            result = self.rpc(
                "tools/call", {"name": "inspection_decide", "arguments": {"approval": approval}}
            )
            self.assertFalse(result["isError"], result)
            self.assertEqual(self.service.calls[1], ("decide", approval))
            commands = [command, {"action": "category_create", "fields": {"name": "Haus"}}]
            for arguments in [{}, {"commands": []}, {"command": command, "commands": commands}]:
                result = self.rpc("tools/call", {"name": "inspection_preview", "arguments": arguments})
                self.assertTrue(result["isError"])
            result = self.rpc(
                "tools/call", {"name": "inspection_preview", "arguments": {"commands": commands}}
            )
            self.assertFalse(result["isError"], result)
            control = result.pop("_meta")["machma/approval"]
            self.assertNotIn(control["preview_id"], json.dumps(result))
            self.assertNotIn(control["confirmation"], json.dumps(result))
            self.assertEqual(len(result["structuredContent"]["Vorschau"]), 2)
            self.assertEqual(len(self.service.calls), 3)
            self.assertEqual(self.service.calls[-1][0], "card")
            self.assertEqual(len(self.service.calls[-1][1]["commands"]), 2)
