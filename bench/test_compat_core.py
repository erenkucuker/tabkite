"""Offline integration tests. Put the target tabkite and agent-browser on PATH."""

import base64
import json
import os
import select
import subprocess as sp
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from pages import Handler

BACKEND = ("tabkite", "--backend", "agent-browser")
PAGE = """<!doctype html><html lang=en><meta charset=utf-8><title>Workshop</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>button{min-height:28px} #pad{width:100px;height:32px;overflow:auto}
#pad div{width:800px;height:800px} #source,#target{user-select:none}</style>
<h1>Workshop</h1><a href=/form>Outside</a>
<main><label for=note>Note</label><input id=note placeholder='New note'>
<button id=save data-testid=save title='Commit note' onclick="if(event.isTrusted) report('Saved '+note.value)">Save</button>
<label><input type=checkbox id=flag>Flag</label><button disabled id=locked>Locked</button>
<select multiple id=colors aria-label=Colors><option value=r>Red<option value=g>Green<option value=b>Blue</select>
<br><button id=point onmouseenter="report('Hovered')" onclick="report(event.shiftKey?'Shift':'Clicked')"
 ondblclick="report('Double')" oncontextmenu="event.preventDefault();report('Context')">Point</button>
<button id=ask onclick="report(String(prompt('Note text')))">Prompt</button>
<span id=source onmousedown='window.dragging=event.isTrusted'>Drag me</span>
<span id=target onmouseup="if(window.dragging && event.isTrusted) report('Dropped')">Drop here</span>
<img alt=Badge width=24 height=24 onclick="report('Badge')" src=/badge.svg>
<button id=query onclick="fetch('/data').then(r=>r.json()).then(v=>this.textContent=v[0].tag)">Query</button>
<br><input id=files type=file multiple><a id=file href=/file download=report.txt>Download</a>
<ul><li>East<li>West<li>South</ul><output>Waiting</output></main>
<div id=pad><div></div></div><div hidden id=hidden>Hidden</div>
<div style='height:2400px'></div><button id=bottom>Bottom</button>
<script>
function report(s){document.querySelector('output').textContent=s}
window.keys=[];note.onkeydown=e=>keys.push(e.key);note.onkeyup=e=>keys.push('up:'+e.key);
</script></html>"""
FILE = b"offline report\n"


class Fixture(Handler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/work":
            mime, data = "text/html; charset=utf-8", PAGE.encode()
        elif path == "/file":
            mime, data = "application/octet-stream", FILE
        elif path == "/data":
            mime, data = "application/json", b'[{"tag":"Fetched"}]'
        elif path == "/badge.svg":
            mime, data = "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        elif path == "/guide.md":
            mime, data = (
                "text/markdown",
                b"# Manual\n## Start\nBegin here.\n## End\nFinished.\n",
            )
        elif path == "/llms.txt":
            mime, data = "text/plain", b"# Manual\n## Pages\n- [Guide](/guide.md)\n"
        elif path == "/llms-full.txt":
            mime, data = "text/plain", b"# Complete guide\nFull document.\n"
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Sandbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.base = f"http://127.0.0.1:{server.server_port}"
        cls.work = cls.base + "/work"

    def setUp(self):
        # Keep Unix socket names short, including on macOS. No inherited config,
        # proxy, provider, credential, browser profile or auto-connect settings.
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.session = "s" + uuid.uuid4().hex[:10]
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": temp.name,
            "TMPDIR": temp.name,
            "AGENT_BROWSER_SESSION": self.session,
            "AGENT_BROWSER_NAMESPACE": "n" + uuid.uuid4().hex[:10],
            "AGENT_BROWSER_ALLOWED_DOMAINS": "127.0.0.1",
            "AGENT_BROWSER_DEFAULT_TIMEOUT": "3500",
            "AGENT_BROWSER_NO_VERSION_CHECK": "1",
            "AGENT_BROWSER_NO_AUTO_DIALOG": "1",
            "AGENT_BROWSER_DOWNLOAD_PATH": temp.name,
        }

    def cli(self, *args, stdin="", status=0):
        r = sp.run(
            [*BACKEND, "--json", *args],
            input=stdin,
            text=True,
            env=self.env,
            cwd=self.root,
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(r.returncode, status, (args, r.stdout, r.stderr))
        result = json.loads(r.stdout)
        if isinstance(result, list):
            return result
        self.assertEqual(result["success"], status == 0, result)
        return result if status else result["data"]

    def ref(self, snap, label):
        matches = ["@" + k for k, v in snap["refs"].items() if v["name"] == label]
        self.assertEqual(len(matches), 1, (label, snap))
        return matches[0]

    def upload_files(self):
        paths = [self.root / name for name in ("one file.txt", "two.txt")]
        for path in paths:
            path.write_text(path.stem)
        return list(map(str, paths))


class CLI(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.cli, "close")
        opened = self.cli("--no-auto-connect", "open", self.work)
        launch = opened["lifecycle"]["effectiveLaunch"]
        self.assertTrue(launch["browserLaunched"])
        self.assertEqual(launch["engine"], "chrome")
        self.assertEqual(opened["url"], self.work)

    def js(self, script):
        return self.cli("eval", script)["result"]

    def text(self, selector="output"):
        return self.cli("get", "text", selector)["text"]

    def test_navigation_history_wait_read_eval(self):
        c = self.cli
        c("goto", self.base + "/form")
        c("navigate", self.base + "/dash")
        c("back")
        self.assertEqual(c("get", "title")["title"], "Form")
        c("forward")
        self.assertEqual(c("get", "url")["url"], self.base + "/dash")
        c("click", "button")
        self.assertEqual(self.text("h1"), "Count 1")
        c("reload")
        self.assertEqual(self.text("h1"), "Count 0")
        c("pushstate", "/chapter")
        self.assertEqual(
            c("wait", "--url", "**/chapter")["url"], self.base + "/chapter"
        )
        self.assertEqual(self.text("h1"), "Count 0")
        for state in ["domcontentloaded", "load", "networkidle"]:
            self.assertEqual(c("wait", "--load", state)["state"], state)
        self.assertEqual(c("wait", "5")["ms"], 5)
        self.js(
            "setTimeout(()=>document.querySelector('h1').textContent='Updated',120)"
        )
        c("wait", "--text", "Updated")
        c("wait", "--fn", "document.querySelector('h1').textContent==='Updated'")
        self.assertIn("Updated", c("read")["content"])
        guide = self.base + "/guide"
        self.assertIn("Begin here.", c("read", guide, "--require-md")["content"])
        self.assertNotIn("Finished.", c("read", guide, "--filter", "Start")["content"])
        self.assertIn("Start", c("read", guide, "--outline")["content"])
        self.assertIn("<button", c("read", self.work, "--raw")["content"])
        self.assertIn("Guide", c("read", guide, "--llms", "index")["content"])
        self.assertIn("Full document", c("read", guide, "--llms", "full")["content"])
        script = "const label = 'Türkçe & \"quotes\"';\n[label, document.title]"
        self.assertEqual(
            c("eval", "--stdin", stdin=script)["result"],
            ['Türkçe & "quotes"', "Dashboard"],
        )
        encoded = base64.b64encode(b"document.title").decode()
        self.assertEqual(c("eval", "-b", encoded)["result"], "Dashboard")
        self.assertEqual(c("eval", "NaN")["unserializable"], "NaN")

    def test_find_inspection_and_states(self):
        c = self.cli
        for state, sel in [
            ("attached", "#hidden"),
            ("hidden", "#hidden"),
            ("visible", "#save"),
            ("detached", "#missing"),
        ]:
            c("wait", sel, "--state", state)
        c("wait", "#note")
        c("find", "label", "Note", "fill", "Draft", "--exact")
        self.assertEqual(c("get", "value", "#note")["value"], "Draft")
        c("find", "placeholder", "New note", "fill", "Final")
        c("find", "role", "button", "click", "--name", "Save", "--exact")
        self.assertEqual(self.text(), "Saved Final")
        c("find", "text", "Point", "hover", "--exact")
        self.assertEqual(self.text(), "Hovered")
        c("find", "alt", "Badge", "click")
        self.assertEqual(self.text(), "Badge")
        for locator, value in [("title", "Commit note"), ("testid", "save")]:
            self.assertEqual(c("find", locator, value, "text")["text"], "Save")
        for locator, expected in [
            ("first", "East"),
            ("nth", "West"),
            ("last", "South"),
        ]:
            args = ["1"] if locator == "nth" else []
            self.assertEqual(c("find", locator, *args, "li", "text")["text"], expected)
        self.assertEqual(c("get", "attr", "#save", "title")["value"], "Commit note")
        self.assertEqual(c("get", "count", "li")["count"], 3)
        self.assertIn("<li>East", c("get", "html", "ul")["html"])
        self.assertGreater(c("get", "box", "#save")["width"], 0)
        self.assertEqual(c("get", "styles", "#save")["styles"]["min-height"], "28px")
        self.assertEqual(urlsplit(c("get", "cdp-url")["cdpUrl"]).hostname, "127.0.0.1")
        self.assertFalse(c("is", "visible", "#hidden")["visible"])
        self.assertFalse(c("is", "enabled", "#locked")["enabled"])
        c("find", "label", "Flag", "check")
        self.assertTrue(c("is", "checked", "#flag")["checked"])
        # A valid inspect opens the user's default GUI browser; only test rejection.
        self.assertIn("unknown flag", c("inspect", "--invalid", status=1)["error"])

    def test_keyboard_pointer_drag_scroll(self):
        c = self.cli
        c("fill", "#note", "old")
        c("focus", "#note")
        c("press", "End")
        c("type", "#note", "+")
        c("keyboard", "type", "ab")
        c("key", "Backspace")
        c("keyboard", "inserttext", " λ")
        self.assertEqual(self.js("note.value"), "old+a λ")
        c("keydown", "Shift")
        c("keyup", "Shift")
        keys = self.js("keys")
        self.assertIn("Backspace", keys)
        self.assertNotIn("λ", keys)
        self.assertEqual(keys[-2:], ["Shift", "up:Shift"])
        for action, expected in [("check", True), ("uncheck", False)]:
            c(action, "#flag")
            self.assertEqual(c("is", "checked", "#flag")["checked"], expected)
        c("hover", "#point")
        self.assertEqual(self.text(), "Hovered")
        c("dblclick", "#point")
        self.assertEqual(self.text(), "Double")
        c("click", "#point", "--button", "right")
        self.assertEqual(self.text(), "Context")
        c("click", "#point", "--modifiers", "shift", "--human")
        self.assertEqual(self.text(), "Shift")
        box = c("get", "box", "#point")
        c("mouse", "move", str(box["x"] + 8), str(box["y"] + 8), "--steps", "3")
        c("mouse", "down", "left")
        c("mouse", "up", "left")
        self.assertEqual(self.text(), "Clicked")
        c("drag", "#source", "#target")
        self.assertEqual(self.text(), "Dropped")
        for direction, expected in [("right", 80), ("left", 0)]:
            c("scroll", direction, "80", "-s", "#pad")
            self.assertEqual(self.js("pad.scrollLeft"), expected)
        c("scroll", "down", "120")
        c("scroll", "up", "40")
        self.assertEqual(self.js("scrollY"), 80)
        c("mouse", "wheel", "80", "0")
        c("wait", "--fn", "scrollY>80")
        c("scrollintoview", "#bottom")
        self.assertTrue(
            self.js(
                "document.querySelector('#bottom').getBoundingClientRect().bottom<=innerHeight"
            )
        )

    def test_delta_observe_scoping_and_diffs(self):
        c = self.cli
        self.assertIn("/form", c("snapshot", "-u", "-c")["snapshot"])
        self.assertNotIn("South", c("snapshot", "-d", "1")["snapshot"])
        opts = ["-i", "-s", "main", "--delta"]
        before = c("snapshot", *opts)["snapshot"]
        self.assertNotIn("Outside", before["tree"])
        query = self.ref(before, "Query")
        unchanged = c("snapshot", *opts)["snapshot"]
        self.assertEqual(unchanged["kind"], "unchanged")
        self.assertEqual(unchanged["baseRevision"], before["revision"])
        observed = c("click", query, "--observe")["observation"]
        self.assertTrue(observed["network"]["settled"])
        self.assertGreaterEqual(observed["network"]["requests"], 1)
        patch = observed["snapshot"]
        self.assertEqual(patch["kind"], "delta")
        self.assertEqual(patch["baseRevision"], unchanged["revision"])
        self.assertIn("Fetched", str(patch["treeChange"]["lines"]))
        self.assertEqual(c("snapshot", *opts)["snapshot"]["kind"], "unchanged")
        fresh = c("snapshot", *opts, "--full")["snapshot"]
        self.assertEqual(self.ref(fresh, "Fetched"), query)
        c("snapshot", "-s", "#absent", status=1)
        c("fill", self.ref(fresh, "Note"), "Red")
        c("click", self.ref(fresh, "Save"))
        self.assertEqual(self.text(), "Saved Red")
        baseline = self.root / "before.txt"
        baseline.write_text(c("snapshot", "-s", "output")["snapshot"])
        self.assertEqual(
            c("diff", "snapshot", "-s", "main", status=1)["code"], "baseline_mismatch"
        )
        c("fill", "#note", "Blue")
        c("click", "#save")
        diff = c("diff", "snapshot", "-s", "output")["diff"]
        self.assertIn("Saved Red", diff)
        self.assertIn("Saved Blue", diff)
        self.assertFalse(c("diff", "snapshot")["changed"])
        self.assertTrue(
            c("diff", "snapshot", "-s", "output", "-b", baseline)["changed"]
        )
        png, out = self.root / "base.png", self.root / "diff.png"
        c("screenshot", "#save", png)
        self.assertTrue(
            c("diff", "screenshot", "-s", "#save", "-b", png, "-o", out)["match"]
        )
        self.js("document.querySelector('#save').style.background='red'")
        self.assertGreater(
            c("diff", "screenshot", "-s", "#save", "-b", png, "-o", out)[
                "differentPixels"
            ],
            0,
        )
        self.assertTrue(out.read_bytes().startswith(b"\x89PNG"))
        delta = c("diff", "url", self.work, self.base + "/dash", "-s", "h1", "-c")
        self.assertIn("Workshop", delta["snapshot1"])
        self.assertIn("Count 0", delta["snapshot2"])
        self.assertNotIn("Outside", delta["snapshot1"])

    def test_multiselect_upload_download_and_batch(self):
        c = self.cli
        c("select", "#colors", "g", "b", "--by", "value")
        self.assertEqual(
            self.js("Array.from(colors.selectedOptions,o=>o.value)"), ["g", "b"]
        )
        c("select", "#colors", "Red", "--by", "label")
        self.assertEqual(self.js("colors.value"), "r")
        c("upload", "#files", *self.upload_files())
        self.assertEqual(
            self.js("Promise.all(Array.from(files.files,f=>f.text()))"),
            ["one file", "two"],
        )
        output = self.root / "direct.txt"
        c("download", "#file", output)
        self.assertEqual(output.read_bytes(), FILE)
        c("click", "#file")
        waited = self.root / "waited.txt"
        c("wait", "--download", waited, "--timeout", "3000")
        self.assertEqual(waited.read_bytes(), FILE)
        rows = c(
            "batch", 'fill "#note" "two words"', 'click "#save"', "get text output"
        )
        self.assertEqual(rows[-1]["result"]["text"], "Saved two words")
        commands = [
            ["fill", "#note", "--literal"],
            ["fill", "#save", "bad"],
            ["get", "value", "#note"],
        ]
        for bail in [False, True]:
            rows = c(
                "batch",
                "--omit-command",
                *(["--bail"] if bail else []),
                stdin=json.dumps(commands),
                status=1,
            )
            self.assertEqual([r["index"] for r in rows], [0, 1] if bail else [0, 1, 2])
            self.assertFalse(any("command" in r for r in rows))
            self.assertEqual(rows[1]["code"], "not_editable")
            if not bail:
                self.assertEqual(rows[2]["result"]["value"], "--literal")

    def test_tabs_frames_shadow_dialogs(self):
        c = self.cli
        home = c("tab", "list")["tabs"][0]["tabId"]
        second = c("tab", "new", "--label", "child", self.base + "/frame")
        c("tab", "keep", "live", home)
        self.assertIn("live", [t["keep"] for t in c("tab")["tabs"]])
        c("tab", "keep", "frozen", home)
        c("tab", "keep", "throttled", home)
        c("frame", "iframe")
        self.assertEqual(self.js("location.pathname"), "/child")
        frame = c("snapshot", "-i")
        c("click", self.ref(frame, "Inside frame"))
        c("frame", "main")
        self.assertEqual(self.text(), "Frame accepted")
        c("tab", home)
        self.assertEqual(self.js("document.title"), "Workshop")
        c("tab", "child")
        c("open", self.base + "/shadow")
        c("click", self.ref(c("snapshot", "-i"), "Inside shadow"))
        self.assertEqual(self.text(), "Shadow accepted")
        c("tab", "close", second["targetId"])
        self.assertEqual(c("get", "url")["url"], self.work)
        c("click", "a[href='/form']", "--new-tab")
        self.assertEqual(c("get", "title")["title"], "Form")
        c("tab", "close")
        for action, expected in [("accept", "Ready"), ("dismiss", "null")]:
            c("focus", "#ask")
            self.assertTrue(c("press", "Enter")["dialogOpened"])
            self.assertEqual(c("dialog", "status")["message"], "Note text")
            c("dialog", action, *([expected] if action == "accept" else []))
            self.assertEqual(self.text(), expected)
            self.assertFalse(c("dialog", "status")["hasDialog"])


class MCP(Sandbox):
    @contextmanager
    def server(self, command, *profiles):
        with sp.Popen(
            [*command, "mcp", *profiles],
            cwd=self.root,
            env=self.env,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            text=True,
        ) as proc:
            seq = 0

            def rpc(method, **params):
                nonlocal seq
                msg = {"jsonrpc": "2.0", "method": method, "params": params}
                notify = method.startswith("notifications/")
                if not notify:
                    seq += 1
                    msg["id"] = seq
                print(json.dumps(msg), file=proc.stdin, flush=True)
                if notify:
                    return
                self.assertTrue(select.select([proc.stdout], [], [], 15)[0], msg)
                line = proc.stdout.readline()
                self.assertTrue(line, (msg, proc.poll()))
                reply = json.loads(line)
                self.assertEqual(reply["jsonrpc"], "2.0")
                self.assertEqual(reply["id"], seq)
                self.assertNotIn("error", reply, msg)
                return reply["result"]

            try:
                init = rpc(
                    "initialize",
                    protocolVersion="2025-11-25",
                    capabilities={},
                    clientInfo={"name": "tabkite-bench", "version": "1"},
                )
                self.assertIn("tools", init["capabilities"])
                rpc("notifications/initialized")
                yield init, rpc
            except BaseException:
                proc.kill()
                raise
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except sp.TimeoutExpired:
                    proc.kill()
                    raise
            self.assertEqual(proc.returncode, 0)

    def catalog(self, command, *profiles):
        with self.server(command, *profiles) as (init, rpc):
            pages = []
            cursors = set()
            params = {}
            while True:
                page = rpc("tools/list", **params)
                pages.append(page)
                if not page.get("nextCursor"):
                    break
                cursor = page["nextCursor"]
                self.assertNotIn(cursor, cursors)
                cursors.add(cursor)
                params = {"cursor": cursor}
            return init, pages

    def test_initialize_and_every_catalog_page(self):
        for profile in [
            None,
            "all",
            "core,network,tabs",
            "state",
            "debug",
            "mobile",
            "react",
        ]:
            with self.subTest(profile=profile):
                opts = ("--tools", profile) if profile else ()
                expected = self.catalog(("agent-browser",), *opts)
                actual = self.catalog(BACKEND, *opts)
                self.assertEqual(actual, expected)
                tools = [t for page in actual[1] for t in page["tools"]]
                self.assertTrue(tools)
                self.assertEqual(len(tools), len({t["name"] for t in tools}))
                self.assertTrue(
                    all(t["inputSchema"]["type"] == "object" for t in tools)
                )

    @contextmanager
    def tools(self, *profiles):
        self.addCleanup(self.cli, "close")
        with self.server(BACKEND, *profiles) as (_, rpc):

            def call(tool, /, **args):
                result = rpc("tools/call", name="agent_browser_" + tool, arguments=args)
                self.assertFalse(result.get("isError"), (tool, result["content"]))
                data = result["structuredContent"]
                if tool == "tools_profiles":
                    return data
                self.assertEqual(data["exitCode"], 0, (tool, data))
                response = data["response"]
                if isinstance(response, dict) and "success" in response:
                    self.assertTrue(response["success"], (tool, response))
                    return response["data"]
                return response

            opened = call("open", url=self.work)
            self.assertEqual(opened["url"], self.work)
            self.assertTrue(opened["lifecycle"]["effectiveLaunch"]["browserLaunched"])
            yield call
            self.assertTrue(call("close")["closed"])
            self.assertFalse(self.cli("session", "info")["active"])

    def test_default_profile_live_refs_navigation_and_dialogs(self):
        with self.tools() as m:
            self.assertEqual(m("tools_profiles")["activeProfiles"], ["core"])
            self.assertEqual(m("get_title")["title"], "Workshop")
            self.assertEqual(m("wait_for_load", state="load")["state"], "load")
            m("wait_for_selector", selector="#note", state="visible")
            m("wait_ms", ms=5)
            snap = m("snapshot", selector="main", interactive=True)
            self.assertNotIn("Outside", snap["snapshot"])
            note = self.ref(snap, "Note")
            m("fill", selector=note, text="draft")
            m("press", key="End")
            m("type", selector=note, text=" item")
            m("click", selector=self.ref(snap, "Save"))
            m("wait_for_text", text="Saved draft item")
            self.assertEqual(
                m("get_text", selector="output")["text"], "Saved draft item"
            )
            self.assertIn("Saved draft item", m("read")["content"])
            m("check", selector="#flag")
            self.assertTrue(m("eval", script="flag.checked")["result"])
            m("uncheck", selector="#flag")
            m("select", selector="#colors", by="label", values=["Blue"])
            self.assertEqual(
                m("eval", script="[flag.checked,colors.value]")["result"], [False, "b"]
            )
            self.assertTrue(
                m("scroll", selector="#pad", amount=44, direction="down")["scrolled"]
            )
            image = self.root / "main.png"
            m("screenshot", path=str(image), selector="main")
            self.assertTrue(image.read_bytes().startswith(b"\x89PNG"))
            for action, expected in [
                ("dialog_accept", "Yes"),
                ("dialog_dismiss", "null"),
            ]:
                m("eval", script="document.querySelector('#ask').focus()")
                m("press", key="Enter")
                self.assertEqual(m("dialog_status")["type"], "prompt")
                m(action, **({"text": expected} if action == "dialog_accept" else {}))
                self.assertEqual(m("get_text", selector="output")["text"], expected)
            m("open", url=self.work, capture=["flow"])
            observed = m("click", selector="#query", observe=True)["observation"]
            self.assertIn("Fetched", str(observed["snapshot"]))
            self.assertTrue(
                any(s["command"] == "click #query" for s in m("flow_steps")["steps"])
            )
            self.assertEqual(
                m("flow_save", name="query")["requests"][0]["method"], "GET"
            )
            self.assertIn("query", [f["name"] for f in m("flow_list")["flows"]])
            self.assertEqual(m("flow_run", name="query")["data"], [{"tag": "Fetched"}])
            m("open", url=self.base + "/form")
            m("back")
            self.assertEqual(m("get_url")["url"], self.work)
            m("forward")
            m("reload")
            self.assertEqual(m("get_title")["title"], "Form")
            first = m("tab_list")["tabs"][0]["tabId"]
            other = m("tab_new", url=self.work, label="notes")
            m("tab_switch", tab=first)
            self.assertEqual(m("get_title")["title"], "Form")
            m("tab_close", tab="notes")
            self.assertNotIn(
                other["tabId"], [t["tabId"] for t in m("tab_list")["tabs"]]
            )

    def test_extended_input_files_and_selection(self):
        with self.tools("--tools", "all") as m:

            def js(script):
                return m("eval", script=script)["result"]

            self.assertIn("<li>West", m("get_html", selector="ul")["html"])
            self.assertEqual(
                m("get_attr", selector="#save", name="title")["value"], "Commit note"
            )
            self.assertEqual(m("get_count", selector="li")["count"], 3)
            self.assertEqual(
                m("get_styles", selector="#save")["styles"]["min-height"], "28px"
            )
            self.assertEqual(urlsplit(m("get_cdp_url")["cdpUrl"]).hostname, "127.0.0.1")
            self.assertFalse(m("is_visible", selector="#hidden")["visible"])
            self.assertFalse(m("is_enabled", selector="#locked")["enabled"])
            self.assertFalse(m("is_checked", selector="#flag")["checked"])
            m("find", locator="label", value="Note", action="fill", text="new")
            m("focus", selector="#note")
            m("press", key="End")
            m("keyboard_type", text=" record")
            m("keyboard_insert_text", text=" λ")
            m("keydown", key="Shift")
            m("keyup", key="Shift")
            self.assertEqual(js("keys.slice(-2)"), ["Shift", "up:Shift"])
            self.assertEqual(m("get_value", selector="#note")["value"], "new record λ")
            m("hover", selector="#point")
            self.assertEqual(m("get_text", selector="output")["text"], "Hovered")
            m("dblclick", selector="#point")
            self.assertEqual(m("get_text", selector="output")["text"], "Double")
            box = m("get_box", selector="#point")
            m("mouse_move", x=box["x"] + 5, y=box["y"] + 5)
            m("mouse_down", button="left")
            m("mouse_up", button="left")
            self.assertEqual(m("get_text", selector="output")["text"], "Clicked")
            m("drag", source="#source", target="#target")
            self.assertEqual(m("get_text", selector="output")["text"], "Dropped")
            m("upload", selector="#files", files=self.upload_files())
            self.assertEqual(
                js("Array.from(files.files,f=>f.name)"), ["one file.txt", "two.txt"]
            )
            direct, waited = self.root / "one.bin", self.root / "two.bin"
            m("download", selector="#file", path=str(direct))
            m("click", selector="#file")
            m("wait_for_download", path=str(waited), waitTimeoutMs=3000)
            self.assertEqual([direct.read_bytes(), waited.read_bytes()], [FILE, FILE])
            m("mouse_wheel", dy=100, dx=0)
            m("wait_for_function", expression="scrollY>0")
            m("scroll_into_view", selector="#bottom")
            self.assertTrue(js("scrollY>500"))
            m("pushstate", url="/chapter")
            self.assertEqual(
                m("wait_for_url", url="**/chapter")["url"], self.base + "/chapter"
            )
            other = m("window_new")["tabId"]
            m("open", url=self.base + "/frame")
            m("frame_switch", frame="iframe")
            self.assertEqual(js("location.pathname"), "/child")
            m("click", selector="button")
            m("frame_main")
            self.assertEqual(m("get_text", selector="output")["text"], "Frame accepted")
            other_tabs = [t for t in m("tab_list")["tabs"] if t["tabId"] != other]
            m("tab_keep", tab=other_tabs[0]["tabId"], keep="live")
            self.assertIn("live", [t["keep"] for t in m("tab_list")["tabs"]])

    def test_network_state_and_owned_session(self):
        with self.tools("--tools", "all") as m:
            self.assertEqual(m("session")["session"], self.session)
            self.assertIn(self.session, m("session_list")["sessions"])
            self.assertEqual(
                m("session_info")["namespace"], self.env["AGENT_BROWSER_NAMESPACE"]
            )
            self.assertTrue(
                m("session_id", scope="cwd", prefix="core")["session"].startswith(
                    "core-"
                )
            )
            self.assertEqual(m("plugin_list")["plugins"], [])
            self.assertIn("core", [s["name"] for s in m("skills_list")])
            self.assertTrue(Path(m("skills_path", name="core")["path"]).is_dir())
            guide = m("skills_get", names=["core"], refs=["commands"])
            self.assertIn("snapshot", guide[0]["files"][0]["content"])
            self.assertFalse(m("auth_list")["profiles"])
            self.assertIn("tools", m("webmcp_list"))
            for area in ["local", "session"]:
                m("storage_set", storageType=area, key="demo", value="blue")
                self.assertEqual(
                    m("storage_get", storageType=area, key="demo")["value"], "blue"
                )
                m("storage_clear", storageType=area)
                self.assertEqual(m("eval", script=area + "Storage.length")["result"], 0)
            m("cookies_set", name="demo", value="green")
            self.assertEqual(m("cookies_get")["cookies"][0]["value"], "green")
            directory = Path(m("state_list")["directory"])
            self.assertTrue(directory.resolve().is_relative_to(self.root.resolve()))
            directory.mkdir(parents=True, exist_ok=True)
            state = directory / f"v2@.{self.session}.default.json"
            m("state_save", path=str(state))
            self.assertEqual(m("state_show", path=str(state))["cookieCount"], 1)
            self.assertEqual(m("state_clean", olderThanDays=10)["cleaned"], 0)
            self.assertEqual(m("state_clear", name=self.session)["deleted"], 1)
            self.assertFalse(m("state_list")["files"])
            m("cookies_clear")
            self.assertFalse(m("cookies_get")["cookies"])
            curl = self.root / "cookies.txt"
            curl.write_text(f'curl {self.work} -b "local=sample"')
            m("cookies_set_curl", file=str(curl))
            self.assertEqual(m("cookies_get")["cookies"][0]["value"], "sample")
            har = self.root / "loopback.har"
            m("network_har_start")
            m("set_headers", headers={"x-color": "blue"})
            m("network_route", url="**/data", body='{"color":"red"}')
            fetch = "fetch('/data').then(r=>r.json())"
            self.assertEqual(m("eval", script=fetch)["result"], {"color": "red"})
            req = m("network_requests", filter="/data")["requests"][-1]
            self.assertEqual(req["headers"]["x-color"], "blue")
            self.assertIn("red", str(m("network_request", requestId=req["requestId"])))
            m("network_unroute", url="**/data")
            self.assertEqual(m("eval", script=fetch)["result"], [{"tag": "Fetched"}])
            m("network_har_stop", path=str(har))
            self.assertIn(
                self.base + "/data",
                [
                    e["request"]["url"]
                    for e in json.loads(har.read_text())["log"]["entries"]
                ],
            )
            for offline in [True, False]:
                m("set_offline", enabled=offline)
                self.assertEqual(
                    m("eval", script="navigator.onLine")["result"], not offline
                )
            port = m("stream_enable")["port"]
            self.assertEqual(m("stream_status")["port"], port)
            m("stream_disable")
            self.assertFalse(m("stream_status")["enabled"])

    def test_one_shot_stdin_and_protocol_error(self):
        for tool, args, code in [
            ("session_id", {"scope": "cwd", "prefix": "core"}, 0),
            ("get_text", {}, 2),
        ]:
            with self.subTest(tool=tool):
                replies = []
                for cmd in [("agent-browser",), BACKEND]:
                    result = sp.run(
                        [*cmd, "mcp", "call", "agent_browser_" + tool, "-"],
                        input=json.dumps(args),
                        cwd=self.root,
                        env=self.env,
                        capture_output=True,
                        check=False,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(result.returncode, code, result.stderr)
                    replies.append(json.loads(result.stdout))
                self.assertEqual(*replies)
                if code:
                    self.assertEqual(replies[1]["error"]["code"], -32602)
                else:
                    self.assertFalse(replies[1]["isError"])
                    data = replies[1]["structuredContent"]["response"]["data"]
                    self.assertEqual(Path(data["path"]).resolve(), self.root.resolve())

    def test_page_tool_discovery_result_and_cancel(self):
        with self.tools("--tools", "all") as m:
            register = """
            (document.modelContext || navigator.modelContext).registerTool({
              name:'read_note', description:'Read a note from the workshop',
              inputSchema:{type:'object',properties:{wait:{type:'boolean'}}},
              execute: async ({wait}) => {
                if (wait) await new Promise(() => {});
                return {content:[{type:'text',text:note.value}]};
              }
            })"""
            m("eval", script=register)
            self.assertIn(
                "read_note", [tool["name"] for tool in m("webmcp_list")["tools"]]
            )
            m("fill", selector="#note", text="Local draft")
            read = m(
                "webmcp_invoke", tool="read_note", params={"wait": False}, detach=True
            )
            result = m("webmcp_result", invocationId=read["invocationId"])
            self.assertEqual(result["output"]["content"][0]["text"], "Local draft")
            pending = m(
                "webmcp_invoke", tool="read_note", params={"wait": True}, detach=True
            )
            cancelled = m("webmcp_cancel", invocationId=pending["invocationId"])
            self.assertEqual(cancelled["status"], "canceled")

    @unittest.skipUnless(
        Path("node_modules/react/umd/react.production.min.js").is_file()
        and Path("node_modules/react-dom/umd/react-dom.production.min.js").is_file(),
        "Run from the benchmark directory with the local React UMD packages",
    )
    def test_react_inventory_and_recorded_updates(self):
        self.env["AGENT_BROWSER_ENABLE"] = "react-devtools"
        with self.tools("--tools", "all") as m:
            m("open", url=self.base + "/react")
            m("wait_for_selector", selector="tbody tr")
            tree = m("react_tree", json=True)
            inventory = next(n for n in tree["nodes"] if n["name"] == "Inventory")
            info = m("react_inspect", id=inventory["id"], json=True)
            self.assertIn("Inventory", info["text"])
            self.assertEqual(m("react_suspense", json=True)["boundaries"], [])
            recorder = m("react_renders_start", json=True)
            m("click", selector="button")
            profile = m("react_renders_stop", json=True)
            self.assertIn(
                "Inventory", [c["name"] for c in profile["components"] if c["count"]]
            )
            self.assertTrue(
                m("remove_init_script", id=recorder["identifier"])["removed"]
            )

    def test_approval_controls_execution(self):
        self.env["AGENT_BROWSER_CONFIRM_ACTIONS"] = "click"
        with self.tools("--tools", "all") as m:
            for action, expected in [("deny", "Waiting"), ("confirm", "Saved")]:
                pending = m("click", selector="#save")
                self.assertTrue(pending["confirmation_required"])
                self.assertEqual(m("get_text", selector="output")["text"], "Waiting")
                m(action, id=pending["confirmation_id"])
                self.assertEqual(
                    m("get_text", selector="output")["text"].strip(), expected
                )

    def test_emulation_diffs_and_diagnostics(self):
        with self.tools("--tools", "all") as m:
            m("set_viewport", width=800, height=660)
            self.assertEqual(
                m("eval", script="[innerWidth,innerHeight]")["result"], [800, 660]
            )
            m("set_media", colorScheme="dark", reducedMotion="reduce")
            self.assertTrue(
                m("eval", script="matchMedia('(prefers-color-scheme:dark)').matches")[
                    "result"
                ]
            )
            self.assertEqual(m("set_geo", latitude=10, longitude=20)["latitude"], 10)
            m("snapshot", selector="main", interactive=False)
            m("click", selector="#save")
            self.assertIn(
                "Saved", m("diff_snapshot", selector="main", interactive=False)["diff"]
            )
            image = str(self.root / "before.png")
            m("screenshot", selector="h1", path=image)
            diff = m(
                "diff_screenshot",
                baseline=image,
                selector="h1",
                output=str(self.root / "diff.png"),
            )
            self.assertTrue(diff["match"])
            delta = m(
                "diff_url", url1=self.work, url2=self.base + "/dash", selector="h1"
            )
            self.assertIn("Count 0", delta["snapshot2"])
            m("open", url=self.work)
            rows = m(
                "batch",
                commands=[["get", "title"], ["get", "count", "li"]],
                omitCommand=True,
            )
            self.assertEqual(rows[1]["result"]["count"], 3)
            pdf = self.root / "work.pdf"
            m("pdf", path=str(pdf))
            self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
            self.assertGreater(m("a11y", selector="main")["counts"]["passes"], 0)
            self.assertEqual(m("vitals")["url"], self.work)
            self.assertEqual(m("highlight", selector="#point")["highlighted"], "#point")
            m(
                "eval",
                script="console.log('local trace');setTimeout(()=>{throw Error('local issue')},0)",
            )
            m("wait_ms", ms=50)
            self.assertIn("local trace", str(m("console")["messages"]))
            self.assertIn("local issue", str(m("errors")["errors"]))
            for name in ["trace", "profiler"]:
                path = self.root / (name + ".json")
                m(name + "_start")
                m("click", selector="#save")
                m(name + "_stop", path=str(path))
                self.assertTrue(path.stat().st_size > 0)
            one, two = self.root / "one.webm", self.root / "two.webm"
            m("record_start", path=str(one))
            m("click", selector="#point")
            m("record_restart", path=str(two))
            m("click", selector="#query", observe=True)
            self.assertGreater(m("record_stop")["frames"], 0)
            for video in [one, two]:
                with video.open("rb") as f:
                    self.assertEqual(f.read(4), b"\x1aE\xdf\xa3")
            m("set_device", device="iPhone 14")
            m("tap", selector="#point")
            self.assertEqual(m("get_text", selector="output")["text"], "Clicked")
            m("swipe", direction="up", amount=150)
            m("wait_for_function", expression="scrollY>0")


if __name__ == "__main__":
    unittest.main()
