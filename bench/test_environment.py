"""End-to-end WebKit environment commands; all tab state and files are temporary."""

import json
import os
import struct
import subprocess
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

PAGE = b"""<!doctype html><title>Environment</title>
<p id="size"></p><p id="state"></p><p id="events"></p><script>
document.querySelector('#size').textContent = [innerWidth, innerHeight, devicePixelRatio].join(' ');
document.querySelector('#state').textContent = JSON.stringify([
  localStorage.getItem('theme'), sessionStorage.getItem('theme'), document.cookie
]);
for (const type of ['popstate', 'navigate']) addEventListener(type, () => {
  document.querySelector('#events').textContent += type + ':' + location.pathname + ' ';
  console.warn('route ' + location.pathname);
});
</script>"""


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if self.path == "/locked":
            self.send_header("Set-Cookie", "locked=fixture; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(PAGE)
        if self.path == "/router":
            self.wfile.write(b"""<script>window.next = {router: {async push(url) {
              if (url === '/cancel') return false;
              await Promise.resolve();
              history.pushState({}, '', url);
              document.querySelector('#events').textContent = 'router:' + url;
              return true;
            }}}</script>""")
        if self.path == "/trace":
            self.wfile.write(b"""<script>
              console.log('fixture note'); console.error('fixture error');
              const xhr = new XMLHttpRequest(); xhr.open('GET','/xhr'); xhr.send();
              fetch('/fetch?part=1').then(r => r.text());
              throw Error('uncaught fixture');
            </script>""")

    def log_message(self, *args):
        pass


class Environment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.addClassCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}"

    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.cwd),
            "TMPDIR": str(self.cwd),
        }
        self.addCleanup(self.cli, "close")
        self.cli("--tab", "main", "open", self.url + "/")

    def cli(self, *args, fail=False, cwd=None):
        result = subprocess.run(
            ["tabkite", "--session", "environment", *args],
            check=False,
            env=self.env,
            cwd=cwd or self.cwd,
            text=True,
            capture_output=True,
            timeout=15,
        )
        if fail:
            self.assertNotEqual(result.returncode, 0, args)
            self.assertTrue(result.stderr.strip(), args)
            return result.stderr
        self.assertEqual(result.returncode, 0, (args, result.stderr))
        return result.stdout.removesuffix("\n")

    def data(self, *args):
        return json.loads(self.cli(*args))

    def test_storage(self):
        for area in ("local", "session"):
            value = f"{area} = 'test'"
            self.cli("storage", area, "set", "theme", value)
            self.cli("storage", area, "set", "__proto__", "kept")
            expected = {"theme": value, "__proto__": "kept"}
            for action in [(), ("list",), ("get",)]:
                self.assertEqual(self.data("storage", area, *action), expected)
            self.assertEqual(self.cli("storage", area, "theme"), value)
            self.assertEqual(self.cli("storage", area, "get", "theme"), value)
            self.assertIsNone(self.data("storage", area, "get", "missing"))
            self.cli("storage", area, "set", "theme", area)
            self.cli("storage", area, "clear", "extra", fail=True)
            self.cli("storage", area, "set", "theme", fail=True)
        self.cli("open", self.url + "/again")
        self.assertEqual(self.data("text", "#state")[:2], ["local", "session"])
        self.cli("storage", "local", "clear")
        self.assertEqual(self.data("storage", "local"), {})
        self.assertEqual(self.cli("storage", "session", "theme"), "session")
        self.cli("storage", "session", "clear")
        self.assertEqual(self.data("storage", "session"), {})
        self.cli("storage", "invalid", fail=True)
        self.cli("open", "about:blank")
        self.cli("storage", "local", "set", "theme", "opaque", fail=True)

    def test_webcrypto_round_trip_uses_only_the_ephemeral_store(self):
        # Force IndexedDB serialization across documents, not just an in-process clone.
        db = """const request = r => new Promise((ok, fail) => {
          r.onsuccess = () => ok(r.result); r.onerror = () => fail(r.error);
        });
        const open = indexedDB.open('ephemeral-test', 1);
        open.onupgradeneeded = () => open.result.createObjectStore('keys');
        const db = await request(open);"""
        self.cli("eval", "(async () => {" + db + """
          const key = await crypto.subtle.generateKey({name:'AES-GCM',length:128}, false, ['encrypt']);
          const tx = db.transaction('keys', 'readwrite');
          tx.objectStore('keys').put(key, 1);
          await new Promise((ok, fail) => { tx.oncomplete = ok; tx.onabort = () => fail(tx.error); });
          db.close();
        })()""")
        self.cli("reload")
        result = self.data("eval", "(async () => {" + db + """
          const clone = await request(db.transaction('keys').objectStore('keys').get(1));
          db.close();
          return [clone.type, clone.extractable, clone.algorithm.name];
        })()""")
        self.assertEqual(result, ["secret", False, "AES-GCM"])
        events = self.data("events")
        self.assertIn("webcrypto.ephemeral", [entry["type"] for entry in events])

    def test_cookie_scope_and_clear(self):
        self.assertEqual(self.data("cookies"), [])
        self.cli("cookies", "set", "theme", "light", "--domain", "127.0.0.1")
        self.cli(
            "cookies",
            "set",
            "theme",
            "dark=1",
            "--path",
            "/scope",
            "--same-site",
            "Strict",
        )
        self.cli("cookies", "set", "flag", "ok", "--secure", "--same-site", "None")
        cookies = self.data("cookies", "get")
        index = {(c["name"], c["path"]): c for c in cookies}
        self.assertEqual(index["theme", "/scope"]["value"], "dark=1")
        self.assertTrue(index["flag", "/"]["secure"])
        self.cli("open", self.url + "/other")
        visible = self.data("text", "#state")[2]
        self.assertIn("theme=light", visible)
        self.assertNotIn("theme=dark", visible)
        self.cli("open", self.url + "/scope/test")
        self.assertIn("theme=dark=1", self.data("text", "#state")[2])
        self.cli("cookies", "set", "theme", "", "--expires", "0")
        self.assertFalse(
            any(c["name"] == "theme" and c["path"] == "/" for c in self.data("cookies"))
        )
        self.cli("cookies", "clear")
        self.assertEqual(self.data("cookies"), [])

    def test_rejected_cookie_writes_do_not_modify_store(self):
        self.cli("open", self.url + "/locked")
        self.cli("cookies", "set", "ordinary", "visible")
        before = self.data("cookies")
        self.assertTrue(any(c["name"] == "locked" and c["httpOnly"] for c in before))
        self.assertNotIn("locked", self.data("text", "#state")[2])
        for args in [
            ("locked", "replacement"),
            ("a", "b", "--http-only"),
            ("a", "b", "--domain", "localhost"),
            ("a", "b", "--path", "/; Secure"),
            ("a", "b", "--same-site", "None"),
            ("a", "b", "--expires", "later"),
            ("a", "b; Path=/"),
            ("a", "b", "--unknown"),
        ]:
            self.cli("cookies", "set", *args, fail=True)
        self.assertIn("HttpOnly", self.cli("cookies", "clear", fail=True))
        self.assertCountEqual(self.data("cookies"), before)

    def test_viewport_and_screenshots(self):
        self.cli("set", "viewport", "450", "321")
        for args in [("0", "321"), ("1.5", "70"), ("4097", "10"), ("20", "30", "2")]:
            self.cli("set", "viewport", *args, fail=True)
        self.cli("set", "device", "tablet", fail=True)
        self.cli("open", self.url + "/size")
        w, h, scale = map(float, self.cli("text", "#size").split())
        self.assertEqual((w, h), (450, 321))
        child = self.cwd / "client"
        child.mkdir()
        explicit = Path(self.cli("screenshot", "screen.png", cwd=child))
        self.assertTrue(explicit.samefile(child / "screen.png"))
        self.cli("screenshot", str(explicit), fail=True)
        literal = Path(self.cli("screenshot", "--", "-draft.png"))
        self.assertTrue(literal.samefile(self.cwd / "-draft.png"))
        auto = Path(self.cli("screenshot"))
        self.assertTrue(auto.resolve().is_relative_to(self.cwd.resolve()))
        for path in (auto, explicit, literal):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
            png = path.read_bytes()
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(struct.unpack(">II", png[16:24]), (w * scale, h * scale))
            self.assertIn(b"IEND", png[-12:])
        clip = Path(self.cli("screenshot", "--clip", "10", "5", "80", "32", "clip.png", cwd=child))
        self.assertTrue(clip.samefile(child / "clip.png"))
        self.assertEqual(struct.unpack(">II", clip.read_bytes()[16:24]), (80 * scale, 32 * scale))
        self.cli("screenshot", "--clip", "0", "0", "0", "1", fail=True)
        self.cli("open", self.url + "/size")
        self.cli("eval", "document.body.style.minHeight = '1200px'")
        full = Path(self.cli("screenshot", "--full-page"))
        self.assertGreaterEqual(struct.unpack(">II", full.read_bytes()[16:24])[1], 1200 * scale)
        self.assertEqual(json.loads(self.cli("eval", "[innerWidth,innerHeight]")), [450, 321])
        self.cli("screenshot", "--full", fail=True)
        self.cli("screenshot", "missing/child.png", fail=True)

    def test_document_clip_limits_only_the_output(self):
        self.cli("eval", """(() => {
            document.body.style.cssText = 'display:flow-root;margin:0;width:10000px;height:20000px';
            scrollTo(123, 456);
        })()""")
        scale = self.data("eval", "devicePixelRatio")
        capture = ("screenshot", "--full-page")
        for args in [(), ("--clip", "0", "0", "9000", "9000")]:
            self.assertIn("64 megapixels", self.cli(*capture, *args, fail=True))
        self.assertIn(
            "outside document",
            self.cli(*capture, "--clip", "0", "20001", "1", "1", fail=True),
        )
        # Round outward, then limit the oversized request to the document edge.
        clip = Path(self.cli(*capture, "--clip", "9920.5", "19968.25", "10000", "10000"))
        self.assertEqual(struct.unpack(">II", clip.read_bytes()[16:24]), (80 * scale, 32 * scale))
        self.assertEqual(self.data("eval", "[scrollX,scrollY]"), [123, 456])

    def test_pushstate(self):
        target = "/spa?page=2#anchor"
        self.assertEqual(self.cli("pushstate", target), self.url + target)
        self.assertEqual(self.cli("text", "#events"), "popstate:/spa navigate:/spa")
        for args in [("http://127.0.0.1:1/",), ("--bad",), ("/first", "/second")]:
            self.cli("pushstate", *args, fail=True)
        self.assertEqual(self.cli("text", "#events"), "popstate:/spa navigate:/spa")
        self.cli("open", self.url + "/router")
        self.cli("pushstate", "--", "-relative")
        self.assertEqual(self.cli("text", "#events"), "router:/-relative")
        self.cli("pushstate", "/cancel", fail=True)
        self.assertEqual(self.cli("text", "#events"), "router:/-relative")

    def test_trace_filtering_and_independent_clears(self):
        self.cli("open", self.url + "/trace")
        req = ("network", "requests")
        deadline = time.monotonic() + 5
        while True:
            entries = self.data(*req, "--type", "xhr,fetch")
            if {e["type"] for e in entries} == {"fetch", "xmlhttprequest"}:
                break
            if time.monotonic() > deadline:
                self.fail(f"missing resource entries: {entries}")
            time.sleep(0.03)
        self.assertEqual(
            [e["url"] for e in self.data(*req, "--filter", "?part=")],
            [self.url + "/fetch?part=1"],
        )
        for status in ["200", "2xx", "199-201"]:
            docs = self.data(*req, "--type", "document", "--status", status)
            self.assertIn(self.url + "/trace", [e["url"] for e in docs])
        self.assertEqual(self.data(*req, "--status", "4xx"), [])
        self.cli(*req, "--method", "POST", fail=True)
        self.cli(*req, "--status", "404-400", fail=True)
        self.cli(*req, "--clear", "--type", "fetch", fail=True)
        self.cli("console", "--bad", fail=True)
        logs = self.data("console")
        errors = self.data("errors")
        self.assertIn({"level": "log", "text": "fixture note"}, logs)
        self.assertTrue(any("uncaught fixture" in e["text"] for e in errors))
        self.assertTrue(all(e["level"] == "error" for e in errors))
        self.cli("errors", "--clear")
        self.assertEqual(self.data("errors"), [])
        self.assertEqual(self.data("console"), logs)
        self.assertEqual(self.data(*req, "--type", "xhr,fetch"), entries)
        self.cli(*req, "--clear")
        self.assertEqual(self.data(*req), [])
        self.assertEqual(self.data("console"), logs)
        self.cli("open", self.url + "/trace")
        self.cli("console", "--clear")
        self.assertEqual(self.data("console"), [])
        self.assertEqual(self.data("errors"), errors)
        self.cli("pushstate", "/fresh")
        self.assertIn({"level": "warn", "text": "route /fresh"}, self.data("console"))
        self.cli("--tab", "other", "open", self.url + "/")
        self.assertEqual(self.data("--tab", "other", "errors"), [])
        self.cli("--tab", "main", "close")
        self.cli("--tab", "main", "open", self.url + "/")
        self.assertEqual(self.data("--tab", "main", "errors"), [])


if __name__ == "__main__":
    unittest.main()
