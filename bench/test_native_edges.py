"""Offline native WebKit integration tests. Put tabkite and dormer on PATH."""

import json
import os
import re
import socket
import subprocess
import tempfile
import unittest
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from pages import Handler


class Fixture(Handler):
    def do_GET(self):
        if self.path != "/strict":
            return super().do_GET()
        data = """<!doctype html><meta charset=utf-8><title>İşlem</title>
        <main><label>Şehir<input id=city></label>
        <input type=password aria-label=Code>
        <input type=checkbox aria-label=Onay>
        <details id=outer>Before summary<summary><span>Ürün</span></summary>
        After summary<summary id=extra>Second summary</summary><p>İçerik 東京</p>
        <details open><summary>Nested open</summary><h2>Subheading</h2></details>
        <details><summary>Nested closed</summary><p id=inside>Inner text</p></details>
        </details><details>Implicit summary body</details></main>""".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(data)


class NativeEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.base = f"http://127.0.0.1:{server.server_port}"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.cwd = temp.name
        self.env = {"PATH": os.environ["PATH"], "HOME": temp.name, "TMPDIR": temp.name}
        self.session = "ts" + uuid.uuid4().hex[:10]

    def invoke(self, *args, stdin="", status=0):
        p = subprocess.run(
            ["tabkite", "--backend", "webkit", *args],
            env=self.env,
            cwd=self.cwd,
            input=stdin,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(p.returncode, status, (args, p.stdout, p.stderr))
        if status:
            self.assertFalse(p.stdout)
            return p.stderr.removeprefix("tabkite: ").removesuffix("\n")
        return p.stdout.removesuffix("\n")

    def cli(self, *args, **kwargs):
        return self.invoke("--session", self.session, *args, **kwargs)

    def open(self, path):
        self.cli("open", self.base + path)
        self.addCleanup(self.cli, "close")

    def ref(self, snapshot, label):
        refs = re.findall(r"^(@e\d+) " + re.escape(label) + "$", snapshot, re.MULTILINE)
        self.assertEqual(len(refs), 1, (label, snapshot))
        return refs[0]

    def test_identical_forms_in_other_tabs_and_new_documents(self):
        self.open("/form")
        first = self.ref(self.cli("snapshot", "-i"), "textbox Name")
        self.cli("fill", first, "original")
        label = "a" * 32
        self.cli("tab", "new", "--label", label, self.base + "/form")
        second = self.ref(self.cli("snapshot"), "textbox Name")
        self.assertNotEqual(first, second)
        self.assertIn("Stale", self.cli("fill", first, "wrong", status=1))
        self.assertEqual(self.cli("get", "value", second), "")
        self.cli("fill", second, "other")
        self.assertEqual(self.cli("--tab", "t1", "get", "value", first), "original")
        for bad in (label + "b", "T01", "t1", label):
            with self.subTest(label=bad):
                self.cli("tab", "new", "--label", bad, status=1)
                self.assertEqual(self.cli("get", "value", second), "other")
        self.cli("--tab", "t1", "navigate", self.base + "/form?new")
        self.assertIn("Stale", self.cli("--tab", "t1", "get", "value", first, status=1))
        fresh = self.ref(self.cli("--tab", "t1", "snapshot", "--delta"), "textbox Name")
        self.assertNotIn(fresh, (first, second))
        self.assertIn(
            "Stale", self.cli("--tab", "t1", "fill", first, "wrong", status=1)
        )
        self.assertEqual(self.cli("--tab", "t1", "get", "value", fresh), "")
        self.cli("--tab", label, "close")
        self.assertIn("Stale", self.cli("get", "value", second, status=1))
        self.cli("reload")
        self.assertIn("Stale", self.cli("fill", fresh, "wrong", status=1))
        self.assertEqual(self.cli("get", "value", "input"), "")

    def test_label_changes_and_filter_boundaries(self):
        self.open("/form")
        initial = self.cli("snapshot")
        button = self.ref(initial, "button Save")
        self.cli("eval", "document.querySelector('button').textContent='Remove'")
        self.assertIn("Stale", self.cli("click", button, "--observe", status=1))
        self.assertEqual(self.cli("text", "output"), "Waiting")
        patch = self.cli("snapshot", "--delta")
        self.assertEqual(self.ref(patch, "button Remove"), button)
        self.assertEqual(self.cli("snapshot", "-s", "label", "-d", "0"), ": Name")
        self.assertIn("Stale", self.cli("click", button, status=1))
        filtered = self.cli("snapshot", "-s", "label", "-d", "65535", "--delta")
        field = self.ref(filtered, "textbox Name")
        self.assertNotIn("Remove", filtered)
        for args in (("-d", "65536"), ("-d", "-1"), ("-s", ""), ("-s", "#absent")):
            with self.subTest(args=args):
                self.cli("snapshot", *args, status=1)
                self.assertEqual(self.cli("snapshot", "--delta"), "unchanged")
        self.cli("fill", field, "valid")
        self.assertIn("valid", self.cli("snapshot", "--delta"))
        self.assertEqual(self.cli("text", "output"), "Waiting")

    def test_route_and_modal_changes_reset_delta_baseline(self):
        self.open("/form")
        self.cli(
            "eval",
            """
            const dialog = document.createElement('dialog');
            dialog.innerHTML = '<button>Cancel</button>';
            dialog.querySelector('button').onclick = () => dialog.close();
            document.body.append(dialog);
            """,
        )
        original = self.cli("snapshot", "-i")
        field = self.ref(original, "textbox Name")
        self.assertEqual(self.cli("snapshot", "--delta"), "unchanged")
        self.assertEqual(self.cli("pushstate", "/new#item", "--observe"), original)
        self.assertEqual(self.cli("get", "url"), self.base + "/new#item")
        self.cli("eval", "document.querySelector('dialog').showModal()")
        modal = self.cli("snapshot", "--delta")
        cancel = self.ref(modal, "button Cancel")
        self.assertNotIn("Name", modal)
        self.assertIn("Stale", self.cli("fill", field, "wrong", status=1))
        self.assertEqual(self.cli("click", cancel, "--observe"), original)
        self.assertEqual(self.cli("get", "value", field), "")
        self.assertIn("Stale", self.cli("click", cancel, status=1))

    def test_observation_failure_after_trusted_click_does_not_replay(self):
        self.open("/dash")
        self.cli(
            "eval",
            """
            const count = document.querySelector('h1');
            count.id = 'count';
            document.querySelector('button').addEventListener(
              'click', () => count.removeAttribute('id'));
            """,
        )
        self.assertEqual(self.cli("snapshot", "-s", "#count"), ": Count 0")
        error = self.cli("click", "button", "--observe", status=1)
        self.assertIn("action sent; observation failed", error)
        self.assertIn("No matching content", self.cli("snapshot", "--delta", status=1))
        self.assertEqual(self.cli("text", "h1"), "Count 1")
        self.cli("snapshot")
        self.assertIn(": Count 2", self.cli("click", "button", "--observe"))
        self.assertEqual(self.cli("snapshot", "--delta"), "unchanged")

    def test_scoped_observation_reconstructs_distant_unicode_changes(self):
        self.open("/dash")
        self.cli(
            "eval",
            """
            document.querySelector('button').addEventListener('click', () => {
              const rows = document.querySelectorAll('article');
              rows[1].firstChild.data = 'İşlem 東京';
              rows[30].remove();
              rows[58].after('Ek 𐐷');
            }, {once: true});
            """,
        )
        before = self.cli("snapshot", "-s", "main")
        patch = self.cli("click", "button", "--observe")
        self.assertEqual(self.cli("text", "h1"), "Count 1")
        self.assertNotIn("Count", patch)
        self.assertIn("İşlem 東京", patch)
        self.assertIn("Ek 𐐷", patch)
        lines = iter(patch.splitlines())
        self.assertTrue(next(lines).startswith("delta ("))
        rows = before.splitlines()
        limit = len(rows) + 1
        for header in lines:
            match = re.fullmatch(r"delta (\d+) -(\d+) \+(\d+)", header)
            self.assertIsNotNone(match, header)
            start, remove, insert = map(int, match.groups())
            self.assertGreater(start, 0)
            self.assertLessEqual(start + remove, limit)
            rows[start - 1 : start - 1 + remove] = [next(lines) for _ in range(insert)]
            limit = start
        self.assertNotIn(": Sample 30", rows)
        self.assertEqual("\n".join(rows), self.cli("snapshot", "-s", "main"))

    def test_batch_last_errors_and_tab_scoped_deltas(self):
        self.open("/form")
        self.cli("snapshot", "-i")
        self.cli("tab", "new", "--label", "other", self.base + "/form")
        self.cli("snapshot")
        commands = [
            ["fill", "input", "main"],
            ["click", "@e999999", "--observe"],
            ["--tab", "other", "fill", "input", "second", "--observe"],
            ["snapshot", "--delta"],
        ]
        batch = ("--tab", "t1", "batch", "--json", "--omit-command", "--last")
        for bail in (True, False):
            with self.subTest(bail=bail):
                flags = ["--bail"] if bail else []
                rows = json.loads(
                    self.cli(*batch, *flags, stdin=json.dumps(commands), status=1)
                )
                self.assertEqual(
                    [row["index"] for row in rows], [1] if bail else [1, 3]
                )
                self.assertNotIn("command", rows[0])
                self.assertFalse(rows[0]["success"])
                self.assertIn("Stale", rows[0]["error"])
                self.assertEqual(
                    self.cli("get", "value", "input"), "" if bail else "second"
                )
                self.assertEqual(self.cli("snapshot", "--delta"), "unchanged")
                if not bail:
                    self.assertTrue(rows[1]["success"])
                    self.assertRegex(
                        rows[1]["result"], r"^delta .*\n@e\d+ textbox Name = main$"
                    )
                    self.assertEqual(
                        self.cli("--tab", "t1", "snapshot", "--delta"), "unchanged"
                    )

    def test_strict_csp_native_controls_and_redaction(self):
        self.open("/strict")
        snap = self.cli("snapshot")
        city = self.ref(snap, "textbox Şehir")
        code = self.ref(snap, "textbox Code")
        check = self.ref(snap, "checkbox Onay")
        self.cli("fill", city, "İzmir")
        self.assertEqual(self.cli("get", "value", city), "İzmir")
        patch = self.cli("fill", code, "sample-482", "--observe")
        self.assertIn("Code [filled]", patch)
        self.assertNotIn("sample-482", patch)
        self.assertNotIn("sample-482", self.cli("snapshot"))
        self.assertIn("Onay [checked]", self.cli("check", check, "--observe"))
        self.assertEqual(self.cli("is", "checked", check), "true")

    def test_closed_details_only_exposes_summary(self):
        self.open("/strict")
        snap = self.cli("snapshot")
        details = self.ref(snap, "summary Ürün")
        content = (
            "Before summary",
            "After summary",
            "Second summary",
            "İçerik 東京",
            "Nested open",
            "Subheading",
            "Nested closed",
        )
        for source, text in (("snapshot", snap), ("read", self.cli("read"))):
            with self.subTest(source=source, state="collapsed"):
                self.assertIn("Ürün", text)
                for hidden in (*content, "Inner text", "Implicit summary body"):
                    self.assertNotIn(hidden, text)
        self.assertNotIn("Subheading", self.cli("read", "--outline"))
        self.assertIn("Ürün", self.cli("snapshot", "-s", "summary span"))
        for selector in ("#extra", "#outer p", "h2", "#inside"):
            with self.subTest(scope=selector):
                self.assertIn(
                    "No matching content",
                    self.cli("snapshot", "-s", selector, status=1),
                )
        self.cli("snapshot")
        with self.subTest(state="opening"):
            self.assertIn("İçerik 東京", self.cli("click", details, "--observe"))
        expanded = self.cli("snapshot")
        for source, text in (("snapshot", expanded), ("read", self.cli("read"))):
            with self.subTest(source=source, state="expanded"):
                for visible in content:
                    self.assertIn(visible, text)
                self.assertNotIn("Inner text", text)
                self.assertNotIn("Implicit summary body", text)
        self.assertIn("Subheading", self.cli("read", "--outline"))
        inner = self.ref(expanded, "summary Nested closed")
        self.assertIn("Inner text", self.cli("click", inner, "--observe"))
        self.assertIn("Inner text", self.cli("snapshot", "-s", "#inside"))
        self.cli("snapshot")
        self.cli("click", details)
        self.assertIn("Stale", self.cli("click", inner, status=1))
        self.assertNotIn("Inner text", self.cli("snapshot"))

    def test_observe_literal_as_required_argument(self):
        self.open("/form")
        self.cli("fill", "input", "--", "--observe")
        self.cli("click", "button")
        self.assertEqual(self.cli("text", "output"), "Saved --observe")
        with self.subTest(command="wait"):
            self.assertEqual(
                self.cli("wait", "--timeout", "0", "--text", "--observe"), "--observe"
            )
        self.cli("eval", "document.querySelector('button').textContent='--observe'")
        self.cli("fill", "input", "changed")
        with self.subTest(command="find --name"):
            self.cli("find", "role", "button", "click", "--name", "--observe")
            self.assertEqual(self.cli("text", "output"), "Saved changed")
        with self.subTest(command="find fill"):
            self.cli("find", "label", "Name", "fill", "--observe")
            self.assertEqual(self.cli("get", "value", "input"), "--observe")
        self.cli("snapshot")
        with self.subTest(command="find fill and observe"):
            patch = self.cli("find", "label", "Name", "fill", "--clear", "--observe")
            self.assertIn("textbox Name = --clear", patch)
            self.assertEqual(self.cli("get", "value", "input"), "--clear")

    def test_scroll_without_operands_observes_live_position(self):
        self.open("/form")
        self.cli("eval", "document.body.style.minHeight = '2000px'")
        self.cli("snapshot")
        self.assertEqual(self.cli("scroll", "--observe"), "unchanged")
        self.assertGreater(int(self.cli("eval", "scrollY")), 0)

    def test_unicode_literals_and_batch_quoting(self):
        self.open("/form")
        field = self.ref(self.cli("snapshot"), "textbox Name")
        value = "  I\u0307ğüş 中文 𐐷 'a' \"b\" \\ $HOME ;  "
        commands = [["fill", field, value], ["get", "value", field]]
        rows = json.loads(
            self.cli("batch", "--json", stdin=json.dumps(commands, ensure_ascii=False))
        )
        self.assertEqual(rows[-1]["result"], value)
        self.assertIn("I\u0307ğüş 中文 𐐷", self.cli("snapshot", "--delta"))
        for literal in ("--observe", "--clear", "--", ""):
            with self.subTest(literal=literal):
                self.cli("fill", field, "--", literal)
                self.assertEqual(self.cli("get", "value", field), literal)
        self.cli("fill", field, "valid")
        for bad in ("@e0", "@e-1", "@e18446744073709551616"):
            with self.subTest(ref=bad):
                self.cli("fill", bad, "wrong", status=1)
                self.assertEqual(self.cli("get", "value", field), "valid")

    def test_private_session_rejects_oversized_and_incomplete_frames(self):
        self.open("/form")
        directory = Path(self.cwd, ".tabkite")
        path = directory / f"{self.session}.sock"
        for entry in (directory, path, path.with_suffix(".lock")):
            self.assertEqual(entry.stat().st_mode & 0o077, 0, entry)

        def send(frame):
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect(str(path))
                client.sendall(frame)
                if not frame.endswith(b"\n"):
                    client.shutdown(socket.SHUT_WR)
                with client.makefile("rb") as reply:
                    return json.loads(reply.readline())

        limit = 1024 * 1024
        change = json.dumps(["fill", "input", "changed"]).encode()
        for frame in (change.ljust(limit + 1) + b"\n", change):
            ok, error = send(frame)
            self.assertFalse(ok, error)
            self.assertEqual(self.cli("get", "value", "input"), "")
        self.assertEqual(send(b'["get","title"]'.ljust(limit) + b"\n"), [True, "Form"])

    def test_terminal_escapes_page_controls_but_preserves_json_and_pipes(self):
        self.open("/form")
        raw = "İpek\x1b[31m\x07\x08\x7f\u009b0m"
        self.cli("eval", f"document.body.setAttribute('data-test', {json.dumps(raw)})")
        get = ["get", "attr", "body", "data-test"]
        failed = ["batch", json.dumps([get, ["unknown"]])]
        self.assertEqual(self.cli(*get), raw)
        self.assertIn(raw, self.cli(*failed, status=1))

        def terminal(*args, status=0):
            master, slave = os.openpty()
            with (
                os.fdopen(master, "rb", buffering=0) as reader,
                os.fdopen(slave, "wb") as tty,
            ):
                p = subprocess.run(
                    [
                        "tabkite",
                        "--backend",
                        "webkit",
                        "--session",
                        self.session,
                        *args,
                    ],
                    cwd=self.cwd,
                    env=self.env,
                    stdout=tty,
                    stderr=tty,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(p.returncode, status)
                os.set_blocking(master, False)
                return reader.read().decode().rstrip("\r\n")

        escaped = r"İpek\u001b[31m\u0007\u0008\u007f\u009b0m"
        self.assertEqual(terminal(*get), escaped)
        self.assertIn(escaped, terminal(*failed, status=1))
        result = terminal("batch", "--json", json.dumps([get]))
        self.assertNotIn("\u009b", result)
        self.assertEqual(json.loads(result)[0]["result"], raw)

    def test_mcp_oversized_line_does_not_execute_or_lose_session(self):
        def call(i, *args):
            return json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": i,
                    "method": "tools/call",
                    "params": {"name": "tabkite", "arguments": {"args": args}},
                }
            )

        limit = 1024 * 1024
        change = call(3, "fill", "input", "changed")
        wire = "\n".join(
            [
                call(1, "open", self.base + "/form"),
                call(2, "fill", "input", "kept").ljust(limit),
                change.ljust(limit + 1),
                change.ljust(limit + 1) + call(4, "fill", "input", "tail"),
                call(5, "get", "value", "input"),
                call(6, "close"),
            ]
        )
        replies = [
            json.loads(line) for line in self.invoke("mcp", stdin=wire).splitlines()
        ]
        self.assertEqual([r["id"] for r in replies], [1, 2, None, None, 5, 6])
        for reply in replies[2:4]:
            self.assertIn("too large", reply["error"]["message"])
        self.assertEqual(replies[4]["result"]["content"][0]["text"], "kept")

    def test_mcp_errors_do_not_lose_live_session(self):
        def request(i, method, **params):
            return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}

        def call(i, args, **extra):
            return request(
                i, "tools/call", name="tabkite", arguments={"args": args, **extra}
            )

        messages = [
            request(
                0,
                "initialize",
                protocolVersion="2025-06-18",
                capabilities={},
                clientInfo={"name": "bench", "version": "1"},
            ),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            call(1, ["open", self.base + "/form"]),
            call(2, ["fill", "input", "İpek"]),
            "{",
            {"id": "invalid", "jsonrpc": "2.0", "method": 3},
            request(3, "missing"),
            request(4, "tools/call", name="missing", arguments={}),
            call(5, ["fill", "input", 42]),
            call(6, ["click", "@e999999"]),
            call(7, ["click", "button"]),
            call("ok", ["text", "output"]),
            call(8, []),
            call(9, ["fill", "input", "wrong"], unexpected=True),
            call(10, ["get", "value", "input"]),
            call(11, ["close"]),
        ]
        wire = "".join(
            (m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages
        )
        responses = [
            json.loads(line) for line in self.invoke("mcp", stdin=wire).split("\n")
        ]
        self.assertEqual(
            [r["id"] for r in responses],
            [0, 1, 2, None, "invalid", 3, 4, 5, 6, 7, "ok", 8, 9, 10, 11],
        )
        replies = {r["id"]: r for r in responses}
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        for i, expected in (
            (None, -32700),
            ("invalid", -32600),
            (3, -32601),
            (4, -32602),
            (5, -32602),
            (8, -32602),
            (9, -32602),
        ):
            with self.subTest(id=i):
                self.assertEqual(
                    replies[i].get("error", {}).get("code"), expected, replies[i]
                )
        self.assertTrue(replies[6]["result"]["isError"])
        self.assertIn("Stale", replies[6]["result"]["content"][0]["text"])
        for i in (1, 2, 7, "ok", 10, 11):
            self.assertFalse(replies[i]["result"]["isError"], replies[i])
        self.assertEqual(replies["ok"]["result"]["content"][0]["text"], "Saved İpek")
        self.assertEqual(replies[10]["result"]["content"][0]["text"], "İpek")


if __name__ == "__main__":
    unittest.main()
