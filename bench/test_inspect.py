"""Exercise the native inspection CLI on an ephemeral, loopback-only document."""

import base64
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

PAGE = b"""<!doctype html><meta charset=utf-8><title>Field guide</title>
<style>#swatch {display:block;width:91px;height:32px;background:rgb(5, 12, 18)}</style>
<h1>Field guide</h1><p id=intro>Start <b>here</b>.</p>
<h2>Birds</h2><p id=swatch data-kind="night">Owl</p>
<h3>Water birds</h3><p>Heron</p>
<h2>Plants</h2><p>Oak</p>
<p hidden id=hidden>Private draft</p><p style="opacity:0" id=faded>Faded</p>
<label for=field>Given name</label><input id=field placeholder="Your name" value="Ada">
<label>Delivery<input type=checkbox id=box></label><fieldset disabled><input id=locked></fieldset>
<button disabled id=disabled>Disabled</button>
<div role=switch aria-disabled=true aria-checked=true id=switch>Switch</div>
<span id=desc>Send record</span>
<button aria-labelledby=desc aria-label="Wrong name" data-testid='go"now'
 onclick="if(event.isTrusted) result.textContent='Sent '+field.value">Submit <b>now</b></button>
<button title='Preview details' onclick="result.textContent='Previewed'">Preview</button>
<button id=hover onmouseover="result.textContent='Hovered'">Hover</button>
<img alt="Site logo" onclick="result.textContent='Logo'" width=80 height=25>
<ul><li>Alpha</li><li>Beta</li><li>Gamma</li></ul><output id=result>Idle</output>
<script>window.marker = 'Not page content';</script>"""


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


class Inspect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="tsq-", dir="/tmp")
        cls.addClassCleanup(tmp.cleanup)
        cls.cwd = tmp.name
        cls.env = {**os.environ, "HOME": tmp.name}
        cls.env.pop("TABKITE_BACKEND", None)
        cls.env.pop("TABKITE_DORMER", None)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.addClassCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/guide?edition=1"
        cls.addClassCleanup(cls.cli, "close")

    @classmethod
    def cli(cls, *args, stdin=None, success=True):
        p = subprocess.run(
            ["tabkite", "--session", "inspect", *args],
            check=False,
            cwd=cls.cwd,
            env=cls.env,
            input=stdin,
            text=True,
            capture_output=True,
            timeout=15,
        )
        if success != (p.returncode == 0):
            raise AssertionError((args, p.returncode, p.stdout, p.stderr))
        return (p.stdout if success else p.stderr).rstrip("\n")

    def setUp(self):
        self.cli("open", self.url)

    def ref(self, description):
        snapshot = self.cli("snapshot", "-i")
        match = re.search(r"(@e\d+) " + re.escape(description), snapshot)
        self.assertIsNotNone(match, snapshot)
        return match[1]

    def test_page_and_element_properties(self):
        self.assertEqual(self.cli("get", "title"), "Field guide")
        self.assertEqual(self.cli("get", "url"), self.url)
        self.assertEqual(self.cli("get", "text", "#intro"), "Start here.")
        self.assertEqual(self.cli("get", "html", "#intro"), "Start <b>here</b>.")
        self.assertEqual(self.cli("get", "value", "#field"), "Ada")
        self.assertEqual(self.cli("get", "attr", "#swatch", "data-kind"), "night")
        self.assertEqual(self.cli("get", "attr", "#swatch", "no-such-attr"), "")
        self.assertEqual(self.cli("get", "count", "li"), "3")
        self.assertEqual(self.cli("get", "count", "#missing"), "0")
        box = dict(
            line.split(":") for line in self.cli("get", "box", "#swatch").splitlines()
        )
        self.assertEqual((float(box["width"]), float(box["height"])), (91, 32))
        self.assertIn(
            "background-color: rgb(5, 12, 18)", self.cli("get", "styles", "#swatch")
        )
        self.assertIn(
            "not found", self.cli("get", "text", "#missing", success=False).lower()
        )
        self.cli("get", "attr", "li", success=False)
        self.cli("get", "text", "bad');window.marker=4;//", success=False)
        self.assertEqual(self.cli("eval", "window.marker"), '"Not page content"')

    def test_passive_output_respects_native_input_types(self):
        self.cli(
            "eval",
            """
            document.body.innerHTML = `
              <input type=PaSsWoRd role=button id=pin value="sample-pin">
              <input type=HIDDEN role=button tabindex=0 id=token value="sample-token">
              <input type=submit value="Continue">`;
            """,
        )
        for output in (self.cli("snapshot"), self.cli("snapshot", "-i")):
            self.assertRegex(output, r"@e\d+ button pin \[filled\]")
            self.assertIn("button Continue", output)
            self.assertNotIn("sample-pin", output)
            self.assertNotIn("token", output)
        self.assertEqual(self.cli("get", "value", "#pin"), "sample-pin")
        self.assertEqual(self.cli("get", "value", "#token"), "sample-token")
        self.cli("eval", "document.querySelector('#pin').value = 'another-pin'")
        self.assertEqual(self.cli("snapshot", "--delta"), "unchanged")
        for output in (self.cli("read"), self.cli("text")):
            self.assertNotIn("another-pin", output)
            self.assertNotIn("sample-token", output)

    def test_rendered_reads_keep_layout_without_terminal_controls(self):
        self.cli(
            "eval",
            r"""
            document.body.innerHTML = '<h2>Guide\x1b[2J\u202e</h2>' +
              '<pre>one\n\ttwo\x9b</pre>' +
              '<div aria-hidden="TRUE"><h2 id=draft>Private draft</h2></div>';
            """,
        )
        page = self.cli("read")
        self.assertIn("one\n\ttwo", page)
        self.cli("snapshot", "-s", "#draft", success=False)
        for output in (page, self.cli("read", "--outline")):
            self.assertIn("Guide", output)
            self.assertNotIn("Private draft", output)
            self.assertNotRegex(output, r"[\x1b\x9b\u202e]")

    def test_states_refs_and_replacement(self):
        for kind, selector, expected in [
            ("visible", "#intro", "true"),
            ("visible", "#hidden", "false"),
            ("visible", "#faded", "false"),
            ("enabled", "#field", "true"),
            ("enabled", "#locked", "false"),
            ("enabled", "#switch", "false"),
            ("checked", "#switch", "true"),
            ("checked", "#box", "false"),
        ]:
            with self.subTest(kind=kind, selector=selector):
                self.assertEqual(self.cli("is", kind, selector), expected)
        self.cli("is", "visible", "#missing", success=False)
        ref = self.ref("button Disabled")
        self.assertEqual(self.cli("is", "enabled", ref), "false")
        self.assertEqual(self.cli("get", "text", ref), "Disabled")
        self.assertEqual(self.cli("get", "count", ref), "1")
        self.assertEqual(self.cli("find", "first", ref, "text"), "Disabled")
        self.cli("wait", ref, "--state", "attached", "--timeout", "400")
        self.cli("eval", "disabled.replaceWith(disabled.cloneNode(true))")
        self.cli("get", "text", ref, success=False)
        self.cli("wait", "@e999999", "--state", "hidden", success=False)

    def test_nested_ref_queries(self):
        self.cli(
            "eval",
            """
            const host = document.createElement('div');
            document.body.prepend(host);
            host.attachShadow({mode:'open'}).innerHTML = '<button value="one">In shadow</button>';
            const frame = document.createElement('iframe');
            document.body.prepend(frame);
            frame.contentDocument.body.innerHTML = '<button value="two">In frame</button>';
            """,
        )
        for name, value in [("In frame", "two"), ("In shadow", "one")]:
            ref = self.ref("button " + name)
            self.assertEqual(self.cli("get", "text", ref), name)
            self.assertEqual(self.cli("get", "value", ref), value)
            self.assertEqual(self.cli("is", "visible", ref), "true")
            self.cli("wait", ref, "--timeout", "500")

    def test_javascript_programs_and_errors(self):
        script = "const x = 6;\nPromise.resolve({product:x * 7, ok:true});"
        encoded = base64.b64encode(script.encode()).decode()
        for args, data in [
            ([script], None),
            (["--stdin"], script),
            (["-b", encoded], None),
            (["--base64", "--stdin"], encoded + "\n"),
        ]:
            self.assertEqual(
                json.loads(self.cli("eval", *args, stdin=data)),
                {"product": 42, "ok": True},
            )
        for script, expected in [
            ("null", "null"),
            ("void 0", "undefined"),
            ("NaN", "NaN"),
            ("23n", "23n"),
        ]:
            self.assertEqual(self.cli("eval", script), expected)
        self.assertIn(
            "known error", self.cli("eval", "throw Error('known error')", success=False)
        )
        self.cli("eval", "-b", "not:base64", success=False)

    def test_wait_observes_live_dom(self):
        self.cli("wait", "#hidden", "--state", "attached")
        self.cli("wait", "#hidden", "--state", "hidden")
        self.cli("eval", "setTimeout(()=>hidden.hidden=false,150)")
        self.cli("wait", "#hidden", "--timeout", "2000")
        self.assertEqual(self.cli("is", "visible", "#hidden"), "true")
        self.cli("eval", "setTimeout(()=>hidden.remove(),150)")
        self.cli("wait", "#hidden", "--state", "detached", "--timeout", "2000")
        self.assertEqual(self.cli("get", "count", "#hidden"), "0")
        self.cli("eval", "setTimeout(()=>result.textContent='Ready now',150)")
        self.assertEqual(
            self.cli("wait", "--text", "Ready now", "--timeout", "2000"), "Ready now"
        )
        self.cli("eval", "setTimeout(()=>window.done=45,150)")
        self.assertEqual(
            self.cli(
                "wait", "--fn", "Promise.resolve(window.done)", "--timeout", "2000"
            ),
            "45",
        )
        self.cli("eval", "setTimeout(()=>location.hash='finish',150)")
        self.assertEqual(
            self.cli("wait", "--url", "**/guide?edition=1#finish", "--timeout", "2000"),
            self.url + "#finish",
        )
        self.assertEqual(self.cli("wait", "--url", "edition=1"), self.url + "#finish")
        for state in ("domcontentloaded", "load", "networkidle"):
            self.cli("wait", "--load", state, "--timeout", "2000")
        start = time.monotonic()
        self.cli("wait", "80")
        self.assertGreaterEqual(time.monotonic() - start, 0.08)

    def test_url_wildcards_match_literal_punctuation(self):
        self.assertEqual(self.cli("wait", "--url", "*guide*edition=1"), self.url)
        for pattern in ("*guide.edition=1", "/gui*", "*edition=1*1"):
            with self.subTest(pattern=pattern):
                self.cli("wait", "--url", pattern, "--timeout", "100", success=False)

    def test_wait_errors(self):
        for condition in [
            ["#hidden"],
            ["--text", "Private draft"],
            ["--url", "**/wrong"],
            ["--fn", "Promise.resolve(false)"],
        ]:
            with self.subTest(condition=condition):
                error = self.cli("wait", *condition, "--timeout", "100", success=False)
                self.assertIn("timed out", error.lower())
        for args in [
            ["--load", "other"],
            ["--state", "other", "p"],
            ["--text", "x", "--state", "hidden"],
            ["--fn"],
            ["li", "--timeout", "-1"],
            ["li", "--url", "guide"],
        ]:
            self.cli("wait", *args, success=False)

    def test_rendered_page_outline_and_sections(self):
        self.cli("eval", "document.querySelector('h3').textContent='Ponds'")
        page = self.cli("read")
        self.assertIn("### Ponds", page)
        self.assertNotIn("Private draft", page)
        self.assertNotIn("Not page content", page)
        self.assertIn("<h3>Ponds</h3>", self.cli("read", "--raw"))
        outline = self.cli("read", "--outline")
        self.assertIn(self.url, outline)
        self.assertIn("- Field guide\n  - Birds\n    - Ponds\n  - Plants", outline)
        self.assertEqual(
            self.cli("read", "--filter", "BIRDS"),
            "## Birds\n\nOwl\n\n### Ponds\n\nHeron",
        )
        self.assertEqual(self.cli("read", "--filter", "owl"), "## Birds\n\nOwl")
        filtered = self.cli("read", "--filter", "Pond", "--outline")
        self.assertIn("- Ponds", filtered)
        self.assertNotIn("Birds", filtered)
        self.assertEqual(
            self.cli("read", "--filter", "missing"), "No matching page sections"
        )
        self.cli("read", "--filter", success=False)

    def test_locators_text_and_indices(self):
        for locator, expected in [
            (["role", "BUTTON", "--name", "send"], "Submit now"),
            (["role", "heading", "--name", "Birds", "--exact"], "Birds"),
            (["text", "Submit now", "--exact"], "Submit now"),
            (["title", "Preview details"], "Preview"),
            (["testid", 'go"now'], "Submit now"),
            (["first", "li"], "Alpha"),
            (["nth", "1", "li"], "Beta"),
            (["last", "li"], "Gamma"),
            (["nth", "-2", "li"], "Beta"),
        ]:
            with self.subTest(locator=locator):
                self.assertEqual(self.cli("find", *locator, "text"), expected)
        self.cli(
            "find",
            "role",
            "button",
            "text",
            "--name",
            "send record",
            "--exact",
            success=False,
        )
        self.cli(
            "find", "role", "button", "text", "--name", "Wrong name", success=False
        )
        self.cli("find", "nth", "8", "li", "text", success=False)
        self.cli("find", "label", "Given name", "fill", success=False)
        self.cli("find", "testid", 'x"],button,[x="', success=False)
        self.assertEqual(self.cli("get", "text", "#result"), "Idle")

    def test_semantic_actions_target_and_release(self):
        self.cli("find", "label", "Given name", "fill", "Grace")
        self.assertEqual(self.cli("get", "value", "#field"), "Grace")
        self.cli("find", "placeholder", "Your name", "fill", "Lin")
        self.cli("find", "role", "button", "click", "--name", "Send record", "--exact")
        self.assertEqual(self.cli("get", "text", "#result"), "Sent Lin")
        self.cli("find", "label", "Delivery", "check")
        self.assertEqual(self.cli("is", "checked", "#box"), "true")
        self.cli("find", "alt", "Site logo")
        self.assertEqual(self.cli("get", "text", "#result"), "Logo")
        self.cli("find", "text", "Hover", "hover")
        self.assertEqual(self.cli("get", "text", "#result"), "Hovered")
        self.cli("find", "nth", "2", "button", "click")
        self.assertEqual(self.cli("get", "text", "#result"), "Previewed")
        self.cli("find", "first", "button", "click", success=False)
        self.assertNotIn("data-tabkite-find-", self.cli("read", "--raw"))


if __name__ == "__main__":
    unittest.main()
