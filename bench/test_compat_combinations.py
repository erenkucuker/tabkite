"""Compare real Chrome sessions in separate disposable homes, using loopback only."""

import json
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from test_compat_core import BACKEND, Sandbox


class Combinations(Sandbox):
    def compare(self, exercise):
        upstream = Sandbox()
        upstream.setUp()
        self.addCleanup(upstream.doCleanups)
        expected = exercise(upstream, ("agent-browser",))
        actual = exercise(self, BACKEND)
        self.assertEqual(actual, expected)

    def client(self, sandbox, command, *, attach_or_restore=False):
        # --allowed-domains is incompatible with CDP attach and state replay.
        if attach_or_restore:
            del sandbox.env["AGENT_BROWSER_ALLOWED_DOMAINS"]
        sandbox.env["AGENT_BROWSER_AUTO_CONNECT"] = "false"

        def call(*args, mcp=False, compare_status=False):
            if mcp:
                tool, params = args
                argv = ["mcp", "call", "agent_browser_" + tool, json.dumps(params)]
            else:
                argv = ["--json", *args]
            p = subprocess.run(
                [*command, *argv],
                check=False,
                stdin=subprocess.DEVNULL,
                text=True,
                cwd=sandbox.root,
                env=sandbox.env,
                capture_output=True,
                timeout=15,
            )
            if not compare_status:
                self.assertEqual(p.returncode, 0, (command, args, p.stdout, p.stderr))
            reply = json.loads(p.stdout)
            if mcp:
                self.assertEqual(bool(reply.get("isError")), p.returncode != 0, reply)
                body = reply["structuredContent"]
                self.assertEqual(body["exitCode"], p.returncode, reply)
                reply = body["response"]
            self.assertEqual(reply["success"], p.returncode == 0, reply)
            if compare_status:
                return p.returncode, reply.get("error")
            return reply["data"]

        self.addCleanup(call, "close")
        return call

    def open_chrome(self, call, *options):
        page = call("--no-auto-connect", *options, "open", self.work)
        self.assertEqual(page["url"], self.work)
        launch = page["lifecycle"]["effectiveLaunch"]
        self.assertTrue(launch["browserLaunched"])
        self.assertEqual(launch["engine"], "chrome")

    def test_keyboard_type_vs_press(self):
        def exercise(sandbox, command):
            c = self.client(sandbox, command)
            self.open_chrome(c)
            c("focus", "#note")
            c(
                "eval",
                """window.events = [];
                for (const type of ['keydown','keypress','input','keyup'])
                  note.addEventListener(type, e => events.push([type, e.key ?? e.data, e.isTrusted]));
                true""",
            )

            def trace(*args):
                c(*args)
                return c("eval", "[note.value, events.splice(0)]")["result"]

            typed = trace("keyboard", "type", "ab")
            self.assertEqual(typed[0], "ab")
            # Compare the full event stream rather than hard-coding whether a
            # particular upstream version also dispatches keys for keyboard type.
            self.assertEqual(
                [event for event in typed[1] if event[0] == "input"],
                [["input", "a", True], ["input", "b", True]],
            )
            pressed = trace("press", "c")
            self.assertEqual(pressed[0], "abc")
            self.assertEqual(
                pressed[1],
                [
                    [kind, "c", True]
                    for kind in ("keydown", "keypress", "input", "keyup")
                ],
            )
            inserted = trace("keyboard", "inserttext", "de")
            self.assertEqual(inserted, ["abcde", [["input", "de", True]]])
            return typed, pressed, inserted

        self.compare(exercise)

    def prompts(self, sandbox, command, *, capture):
        c = self.client(sandbox, command, attach_or_restore=capture)
        self.open_chrome(c, *(["--capture", "flow"] if capture else []))
        handler = c
        if capture:
            # Captured Enter can stay in flight until Chrome's modal is closed.
            # Attach a second, non-recording session to this test's browser only.
            endpoint = c("get", "cdp-url")["cdpUrl"]
            self.assertEqual(urlsplit(endpoint).hostname, "127.0.0.1")
            handler = partial(c, "--session", sandbox.session + "b")
            self.addCleanup(handler, "close")
            handler("connect", endpoint)
            self.assertEqual(handler("get", "url")["url"], self.work)
        c(
            "eval",
            """ask.onkeydown=e=>keys.push(e.key);
            ask.onkeyup=e=>keys.push('up:'+e.key); true""",
        )
        outcomes = []
        with ThreadPoolExecutor(1) as worker:
            for action, expected in [("dismiss", "null"), ("accept", "New note")]:
                c("focus", "#ask")
                press = worker.submit(c, "press", "Enter")
                if not capture:
                    # With no recorder the same session can respond sequentially.
                    press.result()
                deadline = time.monotonic() + 5
                while not (dialog := handler("dialog", "status"))["hasDialog"]:
                    self.assertLess(time.monotonic(), deadline, dialog)
                accepted = action == "accept"
                handled = handler("dialog", action, *([expected] if accepted else []))
                self.assertTrue(handled["handled"])
                self.assertEqual(handled["accepted"], accepted)
                self.assertEqual(
                    (dialog["type"], dialog["message"]), ("prompt", "Note text")
                )
                self.assertTrue(press.result()["dialogOpened"])
                self.assertFalse(c("dialog", "status")["hasDialog"])
                result = c(
                    "eval",
                    "[document.querySelector('output').textContent, keys.splice(0)]",
                )["result"]
                self.assertEqual(result, [expected, ["Enter", "up:Enter"]])
                outcomes.append(result)
        if capture:
            c("click", "#query")
            c("wait", "--text", "Fetched")
            steps = c("flow", "steps")["steps"]
            self.assertEqual(
                [s["ok"] for s in steps if s["command"] == "press"], [True, True]
            )
            saved = c("flow", "save", "query")
            self.assertEqual(
                [r["url"] for r in saved["requests"]], [self.base + "/data"]
            )
            replay = c("flow", "run", "query")
            self.assertTrue(replay["verified"])
            self.assertEqual(replay["data"], [{"tag": "Fetched"}])
            outcomes.append(replay["data"])
        return outcomes

    def test_standalone_enter_prompt(self):
        self.compare(partial(self.prompts, capture=False))

    def test_captured_enter_with_independent_dialog_handler(self):
        self.compare(partial(self.prompts, capture=True))

    def save_state(self, c):
        self.open_chrome(c, "--restore", "fruit", "--restore-save", "always")
        c("storage", "local", "set", "name", "pear")
        c("storage", "session", "set", "kind", "conference")
        c("cookies", "set", "fruit", "apple")
        saved = c("close")
        self.assertEqual(saved["saveStatus"], "saved")
        return Path(saved["statePath"])

    def restored(self, c, name):
        self.open_chrome(c, "--restore", name)
        values = c("eval", "[localStorage.name, sessionStorage.kind, document.cookie]")[
            "result"
        ]
        self.assertEqual(values, ["pear", "conference", "fruit=apple"])
        return values

    def test_persisted_rename_cli_and_mcp_status_and_integrity(self):
        def exercise(sandbox, command):
            c = self.client(sandbox, command, attach_or_restore=True)
            path = self.save_state(c)
            original = path.read_bytes()
            name = "fruit"
            outcomes = []
            for mcp, target in [(False, "snack"), (True, "dessert")]:
                args = (
                    ("state_rename", {"oldName": name, "newName": target})
                    if mcp
                    else ("state", "rename", name, target)
                )
                status, error = c(*args, mcp=mcp, compare_status=True)
                outcomes.append((status, error))
                (entry,) = c("state", "list")["files"]
                if status:
                    # Compare the failure with live upstream, not a frozen bug string.
                    self.assertTrue(error)
                    self.assertEqual(Path(entry["path"]), path)
                else:
                    self.assertFalse(path.exists())
                    path = Path(entry["path"])
                    name = target
                self.assertEqual(path.read_bytes(), original)
            return outcomes, self.restored(c, name)

        self.compare(exercise)

    def test_copy_state_to_new_restore_key_then_clear_original(self):
        def exercise(sandbox, command):
            c = self.client(sandbox, command, attach_or_restore=True)
            original = self.save_state(c)
            self.open_chrome(c, "--restore", "snack", "--restore-save", "always")
            loaded = c("state_load", {"path": str(original)}, mcp=True)
            self.assertEqual(loaded["skippedOrigins"], [])
            self.assertEqual(c("close")["saveStatus"], "saved")
            self.assertEqual(
                c("state_clear", {"name": "fruit"}, mcp=True)["deleted"], 1
            )
            self.assertFalse(original.exists())
            return self.restored(c, "snack")

        self.compare(exercise)


if __name__ == "__main__":
    unittest.main()
