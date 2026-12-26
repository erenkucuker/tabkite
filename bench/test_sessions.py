"""Offline integration: installed tabkite + Dormer and agent-browser with local Chrome."""

import json
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from pages import serve


class Sessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = serve()

    def setUp(self):
        self.name = "ts" + uuid.uuid4().hex[:10]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = temp.name
        config = Path(self.cwd, "agent.json")
        config.write_text("{}")
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("TABKITE_", "AGENT_BROWSER_"))
        }
        self.env.update(
            AGENT_BROWSER_CONFIG=str(config),
            AGENT_BROWSER_NO_VERSION_CHECK="1",
            AGENT_BROWSER_AUTO_CONNECT="false",
        )
        self.addCleanup(self.finish)

    def finish(self):
        self.cmd("close", check=False, backend="webkit")
        (Path.home() / ".tabkite" / f"{self.name}.lock").unlink(missing_ok=True)

    def cmd(self, *args, backend=None, stdin=None, check=True, cwd=None):
        prefix = ["--backend", backend] if backend else []
        r = subprocess.run(
            ["tabkite", *prefix, "--session", self.name, *args],
            check=False,
            cwd=cwd or self.cwd,
            env=self.env,
            input=stdin,
            text=True,
            capture_output=True,
            timeout=35,
        )
        if check:
            self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        return r

    def test_tabs_history_and_bindings(self):
        self.cmd("goto", self.base + "/form")
        self.cmd("navigate", self.base + "/shop")
        self.cmd("back")
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Form")
        self.cmd("forward")
        self.cmd("reload")
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Shop")
        second = self.cmd(
            "tab", "new", "--label", "form", self.base + "/form"
        ).stdout.strip()
        self.assertIn("form", self.cmd("tab", "list").stdout)
        self.cmd("fill", "input", "Kept")
        self.assertNotEqual(
            self.cmd("tab", "new", "--label", "form", check=False).returncode, 0
        )
        self.cmd("tab", "t1")
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Shop")
        self.assertEqual(
            self.cmd("--tab", "form", "get", "value", "input").stdout.strip(), "Kept"
        )
        self.cmd("tab", second)
        self.cmd("tab", "close")
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Shop")
        self.assertNotEqual(self.cmd("tab", "new").stdout.strip(), second)

    def test_batch_arguments_stdin_errors_and_omission(self):
        form = self.base + "/form"
        fill = "Ada & Bob; $USER"
        batch = [
            ["open", form],
            ["fill", "input", fill],
            ["click", "button"],
            ["text", "output"],
        ]
        reply = self.cmd("batch", "--json", "--omit-command", stdin=json.dumps(batch))
        data = json.loads(reply.stdout)
        self.assertEqual([x["index"] for x in data], list(range(4)))
        self.assertEqual(data[-1]["result"], "Saved " + fill)
        self.assertTrue(all("command" not in x for x in data))
        self.assertEqual(
            self.cmd(
                "batch",
                "--last",
                "fill input 'two words'",
                "click button",
                "text output",
            ).stdout.strip(),
            "Saved two words",
        )
        for bail, value in [(True, "two words"), (False, "end")]:
            flags = ["--bail"] if bail else []
            self.assertNotEqual(
                self.cmd(
                    "batch", *flags, "invalid", "fill input end", check=False
                ).returncode,
                0,
            )
            self.assertEqual(self.cmd("get", "value", "input").stdout.strip(), value)
        for bad in ["batch", 'fill "', "--session other open about:blank"]:
            self.assertNotEqual(
                self.cmd("batch", "fill input replaced", bad, check=False).returncode, 0
            )
            self.assertEqual(self.cmd("get", "value", "input").stdout.strip(), "end")
        self.assertEqual(
            self.cmd("eval", "--stdin", stdin="1 +\n 4").stdout.strip(), "5"
        )
        self.assertEqual(
            self.cmd("eval", "-b", "--stdin", stdin="Misy").stdout.strip(), "4"
        )

    def test_stdin_limits_reject_whole_commands_not_results(self):
        self.cmd("open", self.base + "/form")
        limit = 1024 * 1024
        script = "document.querySelector('input').value='changed'"
        batch = json.dumps([["fill", "input", "changed"]])
        for args, payload in [
            (("eval", "--stdin"), script.ljust(limit + 1)),
            (("batch",), batch.ljust(limit + 1)),
            # Within the stdin limit, but too large after JSON escaping for IPC.
            (("eval", "--stdin"), script + "\n" * (limit // 2)),
        ]:
            with self.subTest(args=args, size=len(payload)):
                error = self.cmd(*args, stdin=payload, check=False)
                self.assertNotEqual(error.returncode, 0)
                self.assertIn("request too large", error.stderr)
                self.assertEqual(self.cmd("get", "value", "input").stdout, "\n")
        commands = [["eval", "'x'.repeat(65536)"]] * 16
        data = self.cmd("batch", "--json", stdin=json.dumps(commands))
        self.assertGreater(len(data.stdout), limit)
        for item in json.loads(data.stdout):
            self.assertEqual(json.loads(item["result"]), "x" * 65536)

    def test_outputs_use_invoking_cwd(self):
        self.cmd("open", self.base + "/form")
        with tempfile.TemporaryDirectory() as directory:
            self.cmd("screenshot", "one.png", cwd=directory)
            self.cmd("batch", "screenshot two.png", cwd=directory)
            for name in ("one.png", "two.png"):
                self.assertEqual(
                    Path(directory, name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n"
                )

    def test_backend_and_namespace_isolation(self):
        self.env["TABKITE_BACKEND"] = "agent-browser"
        self.cmd("open", self.base + "/form", backend="webkit")
        self.cmd("fill", "input", "private", backend="webkit")
        self.addCleanup(self.cmd, "close", backend="agent-browser", check=False)
        self.cmd("open", self.base + "/shop")
        self.assertEqual(
            self.cmd("get", "title", backend="agent-browser").stdout.strip(), "Shop"
        )
        self.assertEqual(
            self.cmd("get", "value", "input", backend="webkit").stdout.strip(),
            "private",
        )
        self.assertEqual(self.cmd("eval", "--stdin", stdin="5+2").stdout.strip(), "7")
        self.assertNotEqual(
            self.cmd("close", backend="invalid", check=False).returncode, 0
        )
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Shop")
        plain = subprocess.run(
            ["agent-browser", "session", "list", "--json"],
            env=self.env,
            cwd=self.cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        self.assertNotIn(self.name, plain.stdout)
        self.assertIn(self.name, self.cmd("session", "list", "--json").stdout)

    def test_missing_backend_does_not_switch_engine(self):
        self.cmd("open", self.base + "/form")
        self.env["TABKITE_AGENT_BROWSER"] = str(Path(self.cwd, "missing"))
        bad = self.cmd(
            "open", self.base + "/shop", backend="agent-browser", check=False
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("TABKITE_AGENT_BROWSER", bad.stderr)
        self.assertEqual(self.cmd("get", "title").stdout.strip(), "Form")


if __name__ == "__main__":
    unittest.main()
