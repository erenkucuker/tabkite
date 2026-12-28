"""Local integration tests for native worker lifetime and MCP file privileges."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from drivers import TK, Browser
from pages import serve


class Worker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = serve()

    def test_idle_webkit_timers_and_subsequent_trusted_action(self):
        with Browser(TK) as browser:
            browser.open(self.base + "/dash")
            ref = browser.target(browser.snapshot(), "Run")
            browser.cmd("eval", "setTimeout(()=>document.title='Ready',100); true")
            time.sleep(1.2)
            self.assertEqual(browser.cmd("get", "title"), "Ready")
            browser.act(ref)
            self.assertEqual(browser.text("h1"), "Count 1")

    def test_reset_discards_all_stores_and_old_references(self):
        calls = [
            ["open", self.base + "/dash"],
            ["eval", "localStorage.x='before'; document.cookie='a=b'; true"],
            ["snapshot", "-i"],
            ["tab", "new", self.base + "/dash"],
            ["reset"],
            ["open", self.base + "/dash"],
            ["eval", "[localStorage.x ?? null, document.cookie]"],
            ["query", json.dumps({"selector": [{"role": "button", "name": "Run"}]})],
            ["eval", "/*" + "a" * 70000 + "*/ document.querySelector('h1').textContent"],
            ["tab", "t1"],
            ["click", "@e1"],
            ["reset"],
            ["open", self.base, "--http-proxy-port", "8080"],
        ]
        frames = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                              "params": {"name": "tabkite", "arguments": {"args": args}}})
                  for i, args in enumerate(calls)]
        proc = subprocess.run([TK, "mcp"], input="\n".join(frames) + "\n", text=True,
                              capture_output=True, check=True, timeout=30)
        replies = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
        self.assertEqual([i for i, r in enumerate(replies) if r["isError"]], [9, 10, 12])
        values = [r["content"][0]["text"] for r in replies]
        self.assertEqual(json.loads(values[6]), [None, ""])
        self.assertEqual(json.loads(values[7]), {"value": 1})
        self.assertEqual(json.loads(values[8]), "Count 0")
        self.assertIn("--allow-proxy", values[12])

    def test_mcp_file_consent_is_set_only_at_startup(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp, "capture.png")
            root = ["open", self.base + "/form", "--upload-root", tmp]
            capture = ["screenshot", "--", str(path)]
            batch = ["batch", json.dumps([capture])]
            calls = [
                ["--tab", "files", *root],
                ["open", self.base + "/form"],
                ["--allow-files", *capture],
                ["batch", json.dumps([["--tab", "other", *root]])],
                batch,
                ["get", "title"],
            ]

            def invoke(*flags):
                requests = [
                    {
                        "jsonrpc": "2.0",
                        "id": i,
                        "method": "tools/call",
                        "params": {"name": "tabkite", "arguments": {"args": args}},
                    }
                    for i, args in enumerate(calls)
                ]
                proc = subprocess.run(
                    [TK, "mcp", *flags],
                    input="".join(json.dumps(r) + "\n" for r in requests),
                    cwd=tmp,
                    env={"HOME": tmp, "TMPDIR": tmp, "PATH": os.environ["PATH"]},
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=True,
                )
                results = [
                    json.loads(line)["result"] for line in proc.stdout.splitlines()
                ]
                self.assertEqual(results[-1]["content"][0]["text"], "Form")
                return [result["isError"] for result in results]

            self.assertEqual(invoke(), [True, False, True, True, True, False])
            self.assertFalse(path.exists())
            self.assertEqual(
                invoke("--allow-files"), [False, False, True, False, False, False]
            )
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(path.stat().st_mode & 0o077, 0)
