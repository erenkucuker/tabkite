"""Exercise compatibility settings in disposable homes. Never load a personal profile."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from pages import PAGES, serve


class Admin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        PAGES[
            "/signin"
        ] = """<title>Login</title><form onsubmit="event.preventDefault();document.querySelector('output').textContent=this.elements.user.value+' '+this.elements.pw.value.length">
        <input id=user name=user autocomplete=username><input id=pw type=password name=pw autocomplete=current-password><button id=save>Enter</button></form><output>Waiting</output>"""
        cls.base = serve()

    def setUp(self):
        # Darwin limits daemon socket paths (including namespace and HOME) to 103 bytes.
        cwd = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(cwd.cleanup)
        self.root = Path(cwd.name)
        self.name = "ts" + uuid.uuid4().hex[:9]
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "AGENT_BROWSER_NAMESPACE": self.name,
            "AGENT_BROWSER_SESSION": self.name,
            "AGENT_BROWSER_NO_VERSION_CHECK": "1",
            "AGENT_BROWSER_AUTO_CONNECT": "false",
        }
        source = Path.home() / ".agent-browser" / "browsers"
        if source.is_dir():
            ab = self.root / ".agent-browser"
            ab.mkdir(mode=0o700)
            (ab / "browsers").symlink_to(source, target_is_directory=True)
        self.addCleanup(self.cli, "close", check=False)

    def cli(self, *args, stdin=None, check=True):
        p = subprocess.run(
            ["tabkite", "--backend", "agent-browser", *args],
            check=False,
            cwd=self.root,
            env=self.env,
            input=stdin,
            text=True,
            capture_output=True,
            timeout=45,
        )
        if check:
            self.assertEqual(p.returncode, 0, (args, p.stdout[:600], p.stderr[:600]))
        return p

    def mcp(self, tool, **args):
        result = self.cli(
            "mcp", "call", "agent_browser_" + tool, "-", stdin=json.dumps(args)
        )
        reply = json.loads(result.stdout)
        self.assertFalse(reply.get("isError"), tool)
        body = reply["structuredContent"]
        self.assertEqual(body["exitCode"], 0, tool)
        return body.get("response", body.get("stdout"))

    def isolated_chrome(self):
        # In particular, never put open/xdg-open on the inspector daemon's PATH.
        tools = self.root / "bin"
        tools.mkdir()
        for program in ("tabkite", "agent-browser"):
            (tools / program).symlink_to(shutil.which(program))
        self.env["PATH"] = str(tools)
        self.env["AGENT_BROWSER_HEADED"] = "false"
        self.cli("open", self.base + "/form")
        self.assertIn("HeadlessChrome/", self.cli("eval", "navigator.userAgent").stdout)

    def test_inspect_active_page_and_retarget(self):
        self.isolated_chrome()
        inspect = """
        const socket = new WebSocket(process.argv[1]);
        socket.onopen = () => socket.send(JSON.stringify({
            id: 1, method: "Runtime.evaluate", params: {expression: "document.title"}
        }));
        socket.onmessage = ({data}) => {
            const r = JSON.parse(data);
            if (r.id === 1) {
                console.log(r.result.result.value);
                socket.close();
            }
        };
        setTimeout(() => process.exit(1), 5000).unref();
        """
        for title in ("Form", "Dashboard"):
            if title == "Dashboard":
                self.cli("tab", "new", self.base + "/dash")
            url = urlsplit(self.mcp("inspect")["data"]["url"])
            self.assertEqual(url.hostname, "127.0.0.1")
            actual = subprocess.check_output(
                ["node", "-e", inspect, f"ws://127.0.0.1:{url.port}/ws"],
                text=True,
                timeout=8,
                cwd=self.root,
            )
            self.assertEqual(actual.strip(), title)
            self.assertEqual(self.cli("get", "title").stdout.strip(), title)

    def test_headless_clipboard_read_write_and_shortcut_parity(self):
        # Headless Chrome uses a process-local ClipboardNonBacked. Do not run
        # clipboard commands against an attached or headed browser.
        self.isolated_chrome()
        endpoint = json.loads(self.cli("get", "cdp-url", "--json").stdout)["data"][
            "cdpUrl"
        ]
        self.assertEqual(urlsplit(endpoint).hostname, "127.0.0.1")
        grant = """
        const socket = new WebSocket(process.argv[1]);
        socket.onopen = () => socket.send(JSON.stringify({
            id: 1, method: "Browser.grantPermissions",
            params: {origin: process.argv[2], permissions:["clipboardReadWrite", "clipboardSanitizedWrite"]}
        }));
        socket.onmessage = e => console.log(e.data);
        process.stdin.resume().on('end', () => socket.close());
        setTimeout(() => process.exit(1), 12000).unref();
        """
        with subprocess.Popen(
            ["node", "-e", grant, endpoint, self.base],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=self.root,
        ) as client:
            self.assertIn("result", json.loads(client.stdout.readline()))
            text = "İzmir 東京 " + self.name
            self.mcp("clipboard_write", text=text)
            self.assertEqual(self.mcp("clipboard_read")["data"]["text"], text)
            # Compare actual edits as well as dispatch. A successful key chord
            # alone does not imply that Chrome performed a clipboard operation.
            self.cli(
                "eval",
                """window.keys = [];
                document.addEventListener('keydown', e => {
                  if (e.ctrlKey || e.metaKey) keys.push(e.key);
                }); true""",
            )

            def exercise(mcp):
                observed = {}
                for action, key in (("copy", "c"), ("paste", "v")):
                    self.cli("clipboard", "write", text)
                    self.cli("fill", "input", "Orchard")
                    self.cli(
                        "eval",
                        "document.querySelector('input').select(); keys.length=0;true",
                    )
                    if mcp:
                        self.mcp("clipboard_" + action)
                    else:
                        subprocess.run(
                            ["agent-browser", "clipboard", action],
                            cwd=self.root,
                            env=self.env,
                            check=True,
                            timeout=8,
                            capture_output=True,
                        )
                    self.assertEqual(
                        self.cli("eval", "keys.includes('" + key + "')").stdout.strip(),
                        "true",
                    )
                    observed[action] = (
                        self.cli("clipboard", "read")
                        if action == "copy"
                        else self.cli("get", "value", "input")
                    ).stdout.strip()
                return observed

            direct = exercise(False)
            actual = exercise(True)
            self.assertEqual(actual, direct)
            for action, value in {"copy": "Orchard", "paste": text}.items():
                if actual[action] != value:
                    print(
                        f"Upstream and Tabkite: clipboard {action} sent keys without the expected edit"
                    )

    def test_chat_without_gateway_does_not_execute(self):
        self.cli("open", self.base + "/dash")
        r = self.cli(
            "mcp",
            "call",
            "agent_browser_chat",
            "-",
            stdin=json.dumps({"message": "Click the button"}),
            check=False,
        )
        self.assertEqual(r.returncode, 1)
        self.assertTrue(json.loads(r.stdout)["isError"])
        self.assertIn("AI_GATEWAY_API_KEY", r.stdout)
        self.assertEqual(self.cli("get", "text", "h1").stdout.strip(), "Count 0")

    def test_mcp_local_vault(self):
        secret = uuid.uuid4().hex
        self.mcp(
            "auth_save",
            name=self.name,
            url=self.base + "/signin",
            username="qa",
            password=secret,
            usernameSelector="#user",
            passwordSelector="#pw",
            submitSelector="#save",
        )
        shown = json.dumps(self.mcp("auth_show", name=self.name))
        self.assertIn(self.name, shown)
        self.assertNotIn(secret, shown)
        self.mcp("auth_login", name=self.name)
        self.assertIn("qa 32", self.cli("get", "text", "output").stdout)
        self.mcp("auth_delete", name=self.name)
        self.assertNotIn(self.name, self.cli("auth", "list").stdout)

    def test_mcp_captures_and_state(self):
        self.cli("open", self.base + "/dash")
        state = self.root / "fruit.json"
        self.cli("storage", "local", "set", "snack", "apple")
        self.cli("state", "save", str(state))
        self.cli("storage", "local", "clear")
        self.mcp("state_load", path=str(state))
        self.assertIn("apple", self.cli("storage", "local", "get", "snack").stdout)
        # Loading state visits the saved origins, not the path within each origin.
        self.cli("open", self.base + "/dash")
        for action in ("trace", "profiler"):
            with self.subTest(action=action):
                out = self.root / (action + ".json")
                self.mcp(action + "_start")
                try:
                    self.cli("eval", f"performance.mark('admin-{action}');true")
                    self.cli("click", "button")
                finally:
                    self.mcp(action + "_stop", path=str(out))
                names = {
                    event["name"]
                    for event in json.loads(out.read_text())["traceEvents"]
                }
                self.assertIn("admin-" + action, names)
                self.assertIn("EventDispatch", names)

    def test_lost_pin_does_not_redirect_click(self):
        self.cli("--pin-tab", "open", self.base + "/form")
        target = json.loads(self.cli("tab", "list", "--json").stdout)["data"]["tabs"][0]
        endpoint = json.loads(self.cli("get", "cdp-url", "--json").stdout)["data"][
            "cdpUrl"
        ]
        self.assertEqual(urlsplit(endpoint).hostname, "127.0.0.1")
        other = ["--session", self.name + "b"]
        self.addCleanup(self.cli, *other, "close", check=False)
        self.cli(*other, "connect", endpoint)
        self.cli(*other, "tab", "new", self.base + "/dash")
        locked = self.cli(*other, "tab", "close", target["targetId"], check=False)
        self.assertNotEqual(locked.returncode, 0)
        self.assertIn("tab_locked", locked.stderr)
        # Simulate the browser closing its own tab outside both CLI sessions.
        close_target = """
        const socket = new WebSocket(process.argv[1]);
        socket.onopen = () => socket.send(JSON.stringify({
            id: 1, method: 'Target.closeTarget', params: {targetId: process.argv[2]}
        }));
        socket.onmessage = ({data}) => {
            const r = JSON.parse(data);
            if (r.id === 1) {
                console.log(r.result.success);
                socket.close();
            }
        };
        setTimeout(() => process.exit(1), 5000).unref();
        """
        closed = subprocess.check_output(
            ["node", "-e", close_target, endpoint, target["targetId"]],
            cwd=self.root,
            text=True,
            timeout=8,
        )
        self.assertEqual(closed.strip(), "true")
        lost = self.cli("click", "button", "--json", check=False)
        self.assertNotEqual(lost.returncode, 0)
        self.assertIn("tab_gone", lost.stdout)
        self.assertEqual(
            self.cli(*other, "get", "text", "h1").stdout.strip(), "Count 0"
        )

    def test_session_capacity_and_bulk_close(self):
        # Never enumerate or close sessions outside this test's socket directory.
        self.env["AGENT_BROWSER_SOCKET_DIR"] = str(self.root / "sockets")
        self.env["AGENT_BROWSER_MAX_SESSIONS"] = "2"
        for name in ("α", "beta"):
            self.addCleanup(self.cli, "--session", name, "close", check=False)
            self.cli("--session", name, "open", self.base + "/form")
        refused = self.cli(
            "--session", "third", "open", self.base + "/dash", check=False
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("session", (refused.stdout + refused.stderr).lower())

        def sessions():
            return set(
                json.loads(self.cli("session", "list", "--json").stdout)["data"][
                    "sessions"
                ]
            )

        self.assertEqual(sessions(), {"α", "beta"})
        self.cli("--session", "α", "quit")
        self.addCleanup(self.cli, "--session", "third", "close", check=False)
        self.cli("--session", "third", "open", self.base + "/dash")
        self.assertEqual(sessions(), {"beta", "third"})
        self.cli("close", "--all")
        self.assertFalse(sessions())

    def test_remove_script_across_existing_and_future_tabs(self):
        startup = self.root / "startup.js"
        startup.write_text("window.configured = 'first'")
        self.cli("--init-script", str(startup), "open", self.base + "/form")
        self.cli("tab", "new", self.base + "/dash")
        self.assertIn("first", self.cli("eval", "window.configured").stdout)
        self.cli("removeinitscript", "init-script-1")
        self.assertIn("first", self.cli("eval", "window.configured").stdout)
        self.cli("reload")
        self.assertIn("undefined", self.cli("eval", "typeof window.configured").stdout)
        self.cli("tab", "close")
        self.cli("reload")
        self.assertIn("undefined", self.cli("eval", "typeof window.configured").stdout)
        self.cli("tab", "new", self.base + "/form")
        self.assertIn("undefined", self.cli("eval", "typeof window.configured").stdout)

    def test_local_file_and_jpeg_capture(self):
        page = self.root / "page with spaces.html"
        page.write_text(
            "<meta charset=utf-8><title>Dosya</title><button>İstanbul</button>"
        )
        (self.root / "info.txt").write_text("avocado")
        self.cli("--allow-file-access", "open", page.as_uri())
        self.assertIn("İstanbul", self.cli("get", "text", "button").stdout)
        self.assertIn(
            "avocado", self.cli("eval", "fetch('info.txt').then(r => r.text())").stdout
        )
        captured = self.cli(
            "--screenshot-dir",
            str(self.root),
            "--screenshot-format",
            "jpeg",
            "--screenshot-quality",
            "75",
            "screenshot",
            "--json",
        )
        path = Path(json.loads(captured.stdout)["data"]["path"])
        self.assertEqual(path.resolve().parent, self.root.resolve())
        image = path.read_bytes()
        self.assertTrue(image.startswith(bytes.fromhex("ffd8ff")))
        self.assertTrue(image.endswith(bytes.fromhex("ffd9")))

    def test_restore_never_protects_previous_state(self):
        self.cli("--restore", "food", "open", self.base + "/form")
        self.cli("storage", "local", "set", "fruit", "peach")
        saved = json.loads(self.cli("close", "--json").stdout)["data"]
        original = Path(saved["statePath"])
        contents = original.read_bytes()
        self.cli(
            "--restore",
            "food",
            "--restore-save",
            "never",
            "--restore-check-url",
            "**/form",
            "--restore-check-text",
            "Save",
            "--restore-check-fn",
            "localStorage.fruit === 'peach'",
            "open",
            self.base + "/form",
        )
        self.assertIn("peach", self.cli("storage", "local", "get", "fruit").stdout)
        self.cli("storage", "local", "set", "fruit", "grapes")
        self.cli("exit")
        self.assertEqual(original.read_bytes(), contents)
        self.cli("--state", str(original), "open", self.base + "/form")
        self.assertIn("peach", self.cli("storage", "local", "get", "fruit").stdout)

    def test_isolated_vault_and_local_signin(self):
        secret = uuid.uuid4().hex
        self.cli(
            "auth",
            "save",
            self.name,
            "--url",
            self.base + "/signin",
            "--username",
            "local-only",
            "--password-stdin",
            "--username-selector",
            "#user",
            "--password-selector",
            "#pw",
            "--submit-selector",
            "#save",
            stdin=secret + "\n",
        )
        self.assertIn(self.name, self.cli("auth", "list").stdout)
        data = self.cli("auth", "show", self.name)
        self.assertNotIn(secret, data.stdout + data.stderr)
        self.cli("auth", "login", self.name)
        self.assertIn("local-only 32", self.cli("get", "text", "output").stdout)
        self.cli("auth", "delete", self.name)
        self.assertNotIn(self.name, self.cli("auth", "list").stdout)

    def test_policy_and_allowed_origin(self):
        rules = self.root / "rules.json"
        rules.write_text(json.dumps({"default": "allow", "deny": ["eval", "click"]}))
        self.cli(
            "--action-policy",
            str(rules),
            "--allowed-domains",
            "127.0.0.1",
            "open",
            self.base + "/dash",
        )
        for op in [
            ("click", "button"),
            ("eval", "1+2"),
            ("find", "role", "button", "click", "--name", "Run"),
            ("open", self.base.replace("127.0.0.1", "localhost") + "/shop"),
        ]:
            bad = self.cli(*op, check=False)
            self.assertNotEqual(bad.returncode, 0, op)
        self.assertIn("Count 0", self.cli("get", "text", "h1").stdout)

    def test_confirm_and_deny(self):
        self.cli("--confirm-actions", "click", "open", self.base + "/dash")
        for verb, count in [("deny", 0), ("confirm", 1)]:
            pending = self.cli("--json", "click", "button", check=False)
            request = json.loads(pending.stdout)["data"]
            self.assertTrue(request["confirmation_required"])
            self.cli(verb, request["confirmation_id"])
            self.assertIn(f"Count {count}", self.cli("get", "text", "h1").stdout)

    def test_owned_cdp_connection(self):
        self.cli("open", self.base + "/form")
        endpoint = json.loads(self.cli("get", "cdp-url", "--json").stdout)["data"][
            "cdpUrl"
        ]
        self.assertTrue(endpoint.startswith("ws://127.0.0.1:"))
        other = ["--session", self.name + "b"]
        try:
            self.cli(*other, "connect", endpoint)
            self.cli(*other, "fill", "input", "shared")
            self.assertEqual(self.cli("get", "value", "input").stdout.strip(), "shared")
        finally:
            self.cli(*other, "close", check=False)
        self.assertEqual(self.cli("get", "title").stdout.strip(), "Form")
        try:
            # MCP session names are relative to its parent, not CLI session IDs.
            self.mcp("connect", session=other[1], target=endpoint)
            value = self.mcp("get_value", session=other[1], selector="input")
            self.assertEqual(value["data"]["value"], "shared")
        finally:
            self.mcp("close", session=other[1])
        try:
            self.cli(*other, "--cdp", endpoint, "--pin-tab", "click", "button")
            self.assertEqual(
                self.cli("get", "text", "output").stdout.strip(), "Saved shared"
            )
        finally:
            self.cli(*other, "close", check=False)

    def test_extension_and_startup_settings(self):
        ext = self.root / "extension"
        ext.mkdir()
        (ext / "manifest.json").write_text(
            json.dumps(
                {
                    "manifest_version": 3,
                    "name": "Tab test",
                    "version": "1.0",
                    "content_scripts": [
                        {"matches": ["http://127.0.0.1/*"], "js": ["tag.js"]}
                    ],
                }
            )
        )
        (ext / "tag.js").write_text(
            "document.documentElement.dataset.localExtension='loaded'"
        )
        init = self.root / "page.js"
        init.write_text("window.startedBeforeLoad = document.readyState")
        self.cli(
            "--init-script",
            str(init),
            "--extension",
            str(ext),
            "--user-agent",
            "TabkiteTest/1.0",
            "open",
            self.base + "/form",
        )
        self.cli("wait", "[data-local-extension=loaded]", "--timeout", "4000")
        result = self.cli(
            "eval", "--json", "[window.startedBeforeLoad,navigator.userAgent]"
        )
        self.assertEqual(
            json.loads(result.stdout)["data"]["result"], ["loading", "TabkiteTest/1.0"]
        )

    def test_gestures_and_window(self):
        self.cli("open", self.base + "/dash")
        self.cli("tap", "button")
        self.assertIn("Count 1", self.cli("get", "text", "h1").stdout)
        self.cli("set", "viewport", "420", "300")
        self.cli("swipe", "up", "120")
        self.cli("wait", "--fn", "window.scrollY > 0", "--timeout", "2000")
        self.cli("window", "new")
        self.assertGreaterEqual(
            len(json.loads(self.cli("tab", "list", "--json").stdout)["data"]["tabs"]), 2
        )

    def test_output_boundaries(self):
        self.cli("open", self.base + "/dash")
        data = self.cli("--max-output", "90", "get", "text", "body").stdout
        self.assertIn("Sample 0", data)
        self.assertNotIn("Sample 59", data)
        wrapped = self.cli("--content-boundaries", "get", "text", "h1").stdout
        self.assertIn("Count 0", wrapped)
        self.assertIn("127.0.0.1", wrapped)
        self.assertNotEqual(wrapped.strip(), "Count 0")

    def test_project_only_plugin_registration(self):
        # Only register a project command, never fetch or execute a package.
        self.env.update(npm_config_offline="true", npm_config_ignore_scripts="true")
        self.mcp(
            "plugin_add",
            reference="tabkite-local-only",
            name="text-check",
            capabilities=["text.length"],
            project=True,
            noManifest=True,
        )
        config = self.root / "agent-browser.json"
        (plugin,) = json.loads(config.read_text())["plugins"]
        self.assertEqual(plugin["name"], "text-check")
        self.assertEqual(plugin["capabilities"], ["text.length"])
        self.assertFalse((self.root / ".agent-browser/config.json").exists())

    @unittest.skipUnless(sys.platform == "darwin", "iOS inventory requires macOS")
    def test_device_inventory(self):
        # Do not print device identifiers. Empty inventories are valid.
        inventory = self.mcp("device", action="list")["data"]["devices"]
        self.assertIsInstance(inventory, list)
        cli = json.loads(self.cli("device", "list", "--json").stdout)
        self.assertEqual(len(inventory), len(cli["data"]["devices"]))

    def test_plugin_command(self):
        # A real local plugin implementing a bounded string operation; no external install.
        plugin = self.root / "length.py"
        plugin.write_text(
            'import json,sys\nr=json.load(sys.stdin)\nassert r["type"]=="text.length"\nprint(json.dumps({"protocol":r["protocol"],"success":True,"data":{"size":len(r["request"]["text"])}}))\n'
        )
        config = self.root / "plugins.json"
        config.write_text(
            json.dumps(
                {
                    "plugins": [
                        {
                            "name": "length",
                            "command": sys.executable,
                            "args": [str(plugin)],
                            "capabilities": ["text.length"],
                        }
                    ]
                }
            )
        )
        self.env["AGENT_BROWSER_CONFIG"] = str(config)
        self.assertIn("length", self.cli("plugin", "list").stdout)
        self.assertIn("text.length", self.cli("plugin", "show", "length").stdout)
        res = self.cli(
            "plugin",
            "run",
            "length",
            "text.length",
            "--payload",
            json.dumps({"text": "hello world"}),
            "--json",
        )
        self.assertRegex(res.stdout, r'"size"\s*:\s*11')
        self.assertIn("text.length", json.dumps(self.mcp("plugin_show", name="length")))
        size = self.mcp(
            "plugin_run",
            name="length",
            requestType="text.length",
            payload={"text": "pass"},
        )
        self.assertRegex(json.dumps(size), r'"size"\s*:\s*4')

    def test_skills_and_diagnostics(self):
        self.assertIn("core", self.cli("skills", "list").stdout)
        self.assertIn(
            "snapshot", self.cli("skills", "get", "core", "--ref", "commands").stdout
        )
        profile = self.root / (
            "Library/Application Support/Google/Chrome"
            if sys.platform == "darwin"
            else ".config/google-chrome"
        )
        self.cli("--profile", str(profile), "open", self.base + "/form")
        self.cli("close")
        self.assertIn("Default", self.cli("profiles", "--json").stdout)
        self.assertIn("Default", json.dumps(self.mcp("profiles")))
        self.assertIn(
            "chrome", json.dumps(self.mcp("doctor", offline=True, quick=True)).lower()
        )
        self.assertIn(
            "chrome",
            self.cli(
                "doctor", "--offline", "--quick", "--json", check=False
            ).stdout.lower(),
        )

    def test_mcp_dashboard(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.mcp("dashboard_start", port=port)
        self.addCleanup(self.cli, "dashboard", "stop", check=False)
        self.cli("open", f"http://127.0.0.1:{port}")
        self.assertIn("agent-browser", self.cli("get", "title").stdout.lower())
        self.mcp("dashboard_stop")
        with socket.socket() as s:
            self.assertNotEqual(s.connect_ex(("127.0.0.1", port)), 0)

    def test_dashboard(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = str(s.getsockname()[1])
        self.cli("dashboard", "start", "--port", port)
        self.addCleanup(self.cli, "dashboard", "stop")
        self.cli("open", "http://127.0.0.1:" + port)
        self.assertIn("agent-browser", self.cli("get", "title").stdout.lower())
        self.cli("wait", "body")
        self.assertTrue(self.cli("get", "text", "body").stdout.strip())


if __name__ == "__main__":
    unittest.main()
