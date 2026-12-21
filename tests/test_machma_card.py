import json
import shutil
import socket
import subprocess
import time
import unittest
from pathlib import Path

import requests

HTML = Path(__file__).resolve().parents[1] / "machma_mcp/core/approval.html"
HOST = """
const [html, result, reply, page, compatibility] = arguments;
window.decisions = [];
window.pages = [];
const frame = document.createElement('iframe');
frame.setAttribute('sandbox', 'allow-scripts');
frame.style.cssText = 'border:0;width:100%;height:600px';
document.body.style.margin = '0';
const send = body => frame.contentWindow.postMessage({jsonrpc:'2.0', ...body}, '*');
window.addEventListener('message', ({data, source}) => {
    if (source !== frame.contentWindow) return;
    const {id, method, params} = data;
    if (method === 'ui/initialize' && !compatibility) {
        send({id, result:{protocolVersion:params.protocolVersion}});
    } else if (method === 'ui/notifications/initialized') {
        send({method:'ui/notifications/tool-result', params:result});
    } else if (method === 'ui/notifications/size-changed') {
        frame.style.height = params.height + 'px';
    } else if (method === 'tools/call') {
        if (params.name === 'inspection_page') {
            window.pages.push(params.arguments.page);
            send({id, result:{structuredContent:page}});
        } else {
            window.decisions.push(params);
            send({id, result: reply});
        }
    }
});
frame.srcdoc = html;
document.body.append(frame);
"""


@unittest.skipUnless(
    shutil.which("chromedriver") and shutil.which("google-chrome"), "Chrome und ChromeDriver benötigt"
)
class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        process = subprocess.Popen(["chromedriver", f"--port={port}", "--allowed-ips=127.0.0.1"])
        cls.addClassCleanup(process.wait, 10)
        cls.addClassCleanup(process.terminate)
        cls.http = cls.enterClassContext(requests.Session())
        cls.http.trust_env = False
        url = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                if cls.http.get(url + "/status", timeout=1).ok:
                    break
            except requests.ConnectionError:
                time.sleep(0.1)
        options = {
            "binary": shutil.which("google-chrome"),
            "args": ["--headless", "--disable-background-networking"],
        }
        response = cls.http.post(
            url + "/session",
            json={"capabilities": {"alwaysMatch": {"goog:chromeOptions": options}}},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(response.json()["value"]["message"])
        cls.session = url + "/session/" + response.json()["value"]["sessionId"]
        cls.addClassCleanup(cls.http.delete, cls.session, timeout=10)

    def send(self, path, **params):
        response = self.http.post(self.session + "/" + path, json=params, timeout=10)
        self.assertTrue(response.ok, response.text[:400])
        return response.json()["value"]

    def script(self, source, *args):
        return self.send("execute/sync", script=source, args=list(args))

    def setUp(self):
        self.send("url", url="data:text/html,<!doctype html><body></body>")
        self.control = {
            "preview_id": "c" * 32,
            "confirmation": "Nur in der Karte",
            "test_only": True,
            "expires_at": int(time.time()) + 300,
        }
        self.display = {
            "Testlauf": True,
            "Noch nicht ausgeführt": True,
            "Vorschau": {
                "Aktion": "Prüfzeitplan ändern",
                "Ziel": {"schedule_id": {"id": 27, "name": "Hausbegehung"}},
                "Bisherige Werte": {"frequency": "monthly"},
                "Eingaben": {"frequency": "weekly"},
            },
        }
        self.reply = {
            "structuredContent": {"Status": "Test erfolgreich", "Testlauf": True, "Speicherung": False}
        }

    def mount(self, part=None, page=None, compatibility=False):
        result = {"structuredContent": part or self.display, "_meta": {"machma/approval": self.control}}
        html = HTML.read_text(encoding="utf-8")
        if compatibility:
            init = "window.openai = {toolResponseMetadata: {mcp_tool_result: " + json.dumps(result)
            init += "}, callTool: async () => ({Status: 'Abgebrochen', Speicherung: false})};"
            html = html.replace(
                '<script type="module">', "<script>" + init + '</script><script type="module">'
            )
        self.script(HOST, html, result, self.reply, page, compatibility)
        self.send("frame", id=0)

    def wait_for(self, text):
        for _ in range(80):
            body = self.script("return document.body?.innerText || ''")
            if text in body:
                return body
            time.sleep(0.05)
        self.fail(f"{text} fehlt in {body[:300]}")

    def click(self, selector):
        element = self.send("element", using="css selector", value=selector)
        key = element["element-6066-11e4-a52e-4f735466cecf"]
        self.send(f"element/{key}/click")

    def calls(self):
        self.send("frame/parent")
        return self.script("return window.decisions")

    def test_eight_categories_need_one_trusted_click(self):
        names = [f"Gruppe {i}" for i in range(1, 9)]
        self.control.update(count=8, test_only=False)
        self.display["Testlauf"] = False
        self.display["Vorschau"] = [
            {"Aktion": "Kategorie anlegen", "Ziel": {}, "Bisherige Werte": {}, "Eingaben": {"name": name}}
            for name in names
        ]
        self.reply = {"structuredContent": {"Status": "Bestätigt", "Speicherung": True, "Anzahl": 8}}
        self.mount()
        self.assertIn("8 Kategorien anlegen", self.wait_for("Alle 8 ausführen"))
        self.assertEqual(self.script("return Array.from(document.querySelectorAll('li'), el => el.textContent)"), names)
        self.assertEqual(self.script("return document.querySelectorAll('button').length"), 2)
        self.click("#confirm")
        self.wait_for("Alle 8 Änderungen gespeichert.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        (call,) = self.calls()
        self.assertEqual(call["name"], "inspection_decide")
        self.assertEqual(call["arguments"]["approval"]["decision"], "confirm")

    def test_missing_batch_entry_disables_approval(self):
        self.control["count"] = 3
        self.display["Vorschau"] = [self.display["Vorschau"]] * 2
        self.mount()
        self.wait_for("Keine Freigabe möglich.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        self.assertEqual(self.calls(), [])

    def test_mixed_batch_loads_all_pages_before_cancel(self):
        self.control["count"] = 2
        self.display["Vorschau"] = [
            self.display["Vorschau"],
            {"Aktion": "Kategorie anlegen", "Ziel": {}, "Bisherige Werte": {}, "Eingaben": {"name": "<img>"}},
        ]
        self.reply = {"structuredContent": {"Status": "Abgebrochen", "Speicherung": False}}
        data = json.dumps(self.display, ensure_ascii=False)
        self.mount(
            {"result_id": "b" * 32, "offset": 32, "JSON-Abschnitt": data[:32]},
            {"result_id": "b" * 32, "offset": None, "JSON-Abschnitt": data[32:]},
        )
        content = self.wait_for("Freigabe testen")
        for value in ("1. Prüfzeitplan ändern", "Monatlich", "Wöchentlich", "2. Kategorie anlegen", "<img>"):
            self.assertIn(value, content)
        self.assertFalse(self.script("return !!document.querySelector('img')"))
        self.click("#cancel")
        self.wait_for("Abgebrochen.")
        self.assertEqual(self.calls()[0]["arguments"]["approval"]["decision"], "cancel")

    def test_trial_needs_trusted_click_and_prevents_double_submit(self):
        self.mount()
        self.assertNotIn(self.control["preview_id"], self.wait_for("Freigabe testen"))
        self.script("document.querySelector('#confirm').click()")
        self.assertTrue(self.script("return !document.querySelector('footer').hidden"))
        self.click("#confirm")
        self.wait_for("Freigabe erfolgreich getestet.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "inspection_decide")
        self.assertEqual(calls[0]["arguments"]["approval"]["decision"], "confirm")
        self.assertTrue(calls[0]["arguments"]["approval"]["test_only"])

    def test_cancel_and_untrusted_text_on_mobile(self):
        self.display["Vorschau"]["Eingaben"]["name"] = '<img src=x onerror="alert(1)">'
        self.reply = {"structuredContent": {"Status": "Abgebrochen", "Speicherung": False}}
        self.mount()
        self.wait_for("Freigabe testen")
        self.send("frame/parent")
        self.script("document.querySelector('iframe').style.width='320px'")
        self.send("frame", id=0)
        self.assertFalse(self.script("return !!document.querySelector('img')"))
        self.assertIn("<img", self.script("return document.body.innerText"))
        self.assertTrue(self.script("return document.body.scrollWidth <= document.body.clientWidth"))
        self.click("#cancel")
        self.wait_for("Abgebrochen.")
        self.assertEqual(self.calls()[0]["arguments"]["approval"]["decision"], "cancel")

    def test_expired_preview(self):
        self.control["expires_at"] = int(time.time()) - 1
        self.mount()
        self.wait_for("Vorschau abgelaufen.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        self.assertEqual(self.calls(), [])

    def test_mode_mismatch(self):
        self.display["Testlauf"] = False
        self.mount()
        self.wait_for("Keine Freigabe möglich.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))

    def test_paged_preview_and_unknown_outcome(self):
        self.display["Testlauf"] = self.control["test_only"] = False
        data = json.dumps(self.display, ensure_ascii=False)
        self.reply = {"isError": True}
        self.mount(
            {"result_id": "b" * 32, "offset": 32, "JSON-Abschnitt": data[:32]},
            {"result_id": "b" * 32, "offset": None, "JSON-Abschnitt": data[32:]},
        )
        self.assertIn("Wöchentlich", self.wait_for("Änderung ausführen"))
        self.click("#confirm")
        self.wait_for("Nicht erneut ausführen.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.script("return window.pages"), [{"result_id": "b" * 32, "offset": 32}])

    def test_incomplete_response_stays_disabled(self):
        self.mount({"result_id": "d" * 32, "offset": 1, "JSON-Abschnitt": "{"})
        self.wait_for("Keine Freigabe möglich.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
        self.assertEqual(self.calls(), [])

    def test_chatgpt_compatibility(self):
        self.mount(compatibility=True)
        self.wait_for("Freigabe testen")
        self.click("#cancel")
        self.wait_for("Abgebrochen.")
        self.assertTrue(self.script("return document.querySelector('footer').hidden"))
