"""Run with release tabkite, agent-browser, Node 22+, ffmpeg/ffprobe and local React 18 UMDs."""

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from pages import Handler

CLI = ("tabkite", "--backend", "agent-browser", "--json")
ROWS = [{"name": "berry", "rank": 1}, {"name": "pear", "rank": 2}]
HEAD = """<!doctype html><html lang=en><meta name=viewport content="width=device-width">
<title>Test room</title><link rel=icon href=data:,>"""
PAGE = (
    HEAD
    + """
<h1>Fruit inventory</h1><button id=run onclick="loadRows()">Run</button>
<button id=bad></button><output></output><script>
async function loadRows() {
  document.body.style.backgroundColor = 'orange';
  const rows = await (await fetch('/rows')).json();
  document.querySelector('output').textContent = rows[0].name;
}
</script>"""
)
TOOLS = (
    HEAD
    + """<script>
const tools = document.modelContext || navigator.modelContext;
tools.registerTool({name:'lookup', description:'Search inventory',
  inputSchema:{type:'object',properties:{term:{type:'string'}}},
  execute:({term})=>({content:[{type:'text',text:term.toUpperCase()}]})});
tools.registerTool({name:'slow', description:'Wait for cancellation',
  inputSchema:{type:'object'}, execute:()=>new Promise(()=>{})});
</script>"""
)
REACT = (
    HEAD
    + """
<script src=/react.js></script><script src=/react-dom.js></script><div id=app></div>
<script>
const h=React.createElement;
function Fruit({label}) {
  const [count,step]=React.useState(0);
  return h('button',{onClick:()=>step(count+1)}, label+count);
}
ReactDOM.createRoot(document.querySelector('#app')).render(
  h(React.Suspense,{fallback:'waiting'}, h(Fruit,{label:'berry'})));
</script>"""
)


class AdvancedHandler(Handler):
    def do_GET(self):
        mime = "text/html"
        if self.path == "/rows":
            self.server.reads += 1
            body, mime = json.dumps(ROWS), "application/json"
        elif self.path == "/header":
            body = self.headers.get("X-Fruit", "missing")
        elif self.path == "/auth":
            if (
                self.headers.get("Authorization")
                != "Basic " + base64.b64encode(b"fruit:salad").decode()
            ):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="bench"')
                self.end_headers()
                return
            body = "accepted"
        elif self.path in ("/", "/tools", "/fruit"):
            body = {"/": PAGE, "/tools": TOOLS, "/fruit": REACT}[self.path]
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode())


class Advanced(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AdvancedHandler)
        cls.server.reads = 0
        cls.addClassCleanup(cls.server.server_close)
        Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        config = self.root / "config.json"
        config.write_text("{}")
        # Inherit neither user browser settings nor credentials, proxies or restore paths.
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "AGENT_BROWSER_NAMESPACE": self.root.name,
            "AGENT_BROWSER_SESSION": "advanced",
            "AGENT_BROWSER_CONFIG": str(config),
            "AGENT_BROWSER_NO_VERSION_CHECK": "1",
            "AGENT_BROWSER_DEFAULT_TIMEOUT": "5000",
            "AGENT_BROWSER_IDLE_TIMEOUT_MS": "30000",
            "AGENT_BROWSER_EXECUTABLE_PATH": shutil.which("chromium")
            or shutil.which("google-chrome")
            or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "AGENT_BROWSER_ARGS": (
                "--disable-background-networking,--disable-component-update,--disable-sync,"
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1,"
                "--proxy-server=http://127.0.0.1:1"
            ),
        }
        self.addCleanup(self.cmd, "close")

    def execute(self, *args):
        p = subprocess.run(
            args,
            cwd=self.root,
            env=self.env,
            timeout=15,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p.returncode, 0, (args, p.stdout, p.stderr))
        return json.loads(p.stdout)

    def cmd(self, *args):
        reply = self.execute(*CLI, *args)
        self.assertTrue(reply["success"], reply)
        return reply["data"]

    def js(self, expression):
        return self.cmd("eval", expression)["result"]

    def test_emulation(self):
        self.cmd("open", self.base)
        self.cmd("set", "viewport", "540", "320", "2")
        self.assertEqual(
            self.js("[innerWidth,innerHeight,devicePixelRatio]"), [540, 320, 2]
        )
        self.cmd("set", "media", "dark", "reduced-motion")
        self.assertTrue(
            self.js(
                "matchMedia('(prefers-color-scheme: dark)').matches && "
                "matchMedia('(prefers-reduced-motion: reduce)').matches"
            )
        )
        self.cmd("set", "device", "iPhone 12")
        self.cmd("reload")
        self.assertEqual(
            self.js("[innerWidth,innerHeight,devicePixelRatio]"), [390, 844, 3]
        )
        self.assertIn("iPhone", self.js("navigator.userAgent"))
        self.assertGreater(self.js("navigator.maxTouchPoints"), 0)

    def test_geo(self):
        self.cmd("open", self.base)
        self.cmd("set", "geo", "42", "21")
        url = self.cmd("get", "cdp-url")["cdpUrl"]
        self.assertTrue(url.startswith("ws://127.0.0.1:"))
        # Chrome revokes the origin grant when its granting CDP connection closes.
        grant = """
        const s = new WebSocket(process.argv[1]);
        s.onopen = () => s.send(JSON.stringify({id:1,method:'Browser.grantPermissions',
            params:{origin:process.argv[2],permissions:['geolocation']}}));
        s.onmessage = event => console.log(event.data);
        process.stdin.resume().on('end', () => s.close());
        setTimeout(()=>process.exit(1), 8000).unref();
        """
        with subprocess.Popen(
            ["node", "-e", grant, url, self.base],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as node:
            self.assertIn("result", json.loads(node.stdout.readline()))
            coords = self.js(
                "new Promise((resolve,reject)=>navigator.geolocation.getCurrentPosition("
                "p=>resolve([p.coords.latitude,p.coords.longitude]),reject,{timeout:2000}))"
            )
            self.assertEqual(coords, [42, 21])

    def test_mcp_http_credentials(self):
        self.cmd("open", self.base)
        credentials = json.dumps({"username": "fruit", "password": "salad"})
        reply = self.execute(
            "tabkite",
            "--backend",
            "agent-browser",
            "mcp",
            "call",
            "agent_browser_set_credentials",
            credentials,
        )
        self.assertFalse(reply.get("isError"))
        self.assertEqual(self.js("fetch('/auth').then(r=>r.text())"), "accepted")

    def test_http_settings(self):
        self.cmd("open", self.base)
        self.cmd("set", "headers", '{"X-Fruit":"apricot"}')
        self.assertEqual(self.js("fetch('/header').then(r=>r.text())"), "apricot")
        self.cmd("set", "credentials", "fruit", "salad")
        self.assertEqual(self.js("fetch('/auth').then(r=>r.text())"), "accepted")
        for value in ("on", "off"):
            self.cmd("set", "offline", value)
            online = self.js(
                "Promise.all([navigator.onLine,fetch('/rows').then(()=>true,()=>false)])"
            )
            self.assertEqual(online, [value == "off"] * 2)

    def test_session_storage_cookies_and_state(self):
        self.cmd("open", self.base)
        self.assertEqual(self.cmd("session")["session"], "advanced")
        self.assertEqual(self.cmd("session", "list")["sessions"], ["advanced"])
        info = self.cmd("session", "info")
        self.assertTrue(info["active"])
        self.assertEqual(info["namespace"], self.root.name)
        for store, item in (("local", "plum"), ("session", "lime")):
            self.cmd("storage", store, "set", "fruit", item)
            self.assertEqual(self.cmd("storage", store, "get", "fruit")["value"], item)
        self.cmd(
            "cookies",
            "set",
            "flavor",
            "sweet",
            "--url",
            self.base,
            "--http-only",
            "--path",
            "/",
            "--same-site",
            "Lax",
        )
        self.assertEqual(self.js("document.cookie"), "")
        path = self.root / "state.json"
        self.cmd("state", "save", path)
        state = json.loads(path.read_text())
        self.assertEqual(state["origins"][0]["origin"], self.base)
        self.assertEqual(self.cmd("state", "show", path)["state"], state)
        self.cmd("cookies", "clear")
        self.assertEqual(self.cmd("cookies", "get")["cookies"], [])
        for store in ("local", "session"):
            self.cmd("storage", store, "clear")
            self.assertEqual(self.cmd("storage", store)["data"], {})
        self.cmd("state", "load", path)
        self.assertEqual(
            self.js("[localStorage.fruit,sessionStorage.fruit]"), ["plum", "lime"]
        )
        (cookie,) = self.cmd("cookies", "get")["cookies"]
        self.assertEqual(
            (cookie["name"], cookie["value"], cookie["sameSite"]),
            ("flavor", "sweet", "Lax"),
        )
        self.assertTrue(cookie["httpOnly"])
        jar = self.root / "cookies.txt"
        jar.write_text("jam=berry; crop=apple")
        self.cmd("cookies", "set", "--curl", jar, "--domain", "127.0.0.1")
        self.assertCountEqual(
            self.js("document.cookie.split('; ')"), ["jam=berry", "crop=apple"]
        )

    def test_restore_and_expiry(self):
        self.cmd("--restore", "basket", "open", self.base)
        self.cmd("storage", "local", "set", "cart", "berries")
        self.cmd("close")
        (saved,) = self.cmd("state", "list")["files"]
        path = Path(saved["path"])
        self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
        self.cmd("--restore", "basket", "open", self.base)
        self.assertEqual(self.js("localStorage.cart"), "berries")
        self.cmd("close")
        self.cmd("--restore", "fresh", "open", self.base)
        self.assertIsNone(self.js("localStorage.getItem('cart')"))
        self.cmd("storage", "local", "set", "cart", "grapes")
        self.cmd("close")
        os.utime(path, (1, 1))
        self.cmd("state", "clean", "--older-than", "7")
        self.assertFalse(path.exists())
        self.assertEqual(self.cmd("state", "clear", "fresh")["deleted"], 1)
        self.assertEqual(self.cmd("state", "list")["files"], [])

    def test_network_routes(self):
        self.cmd("open", self.base)
        url = self.base + "/rows"
        fetch = "fetch('/rows').then(r=>r.json())"
        start = self.server.reads
        self.cmd(
            "network",
            "route",
            url,
            "--body",
            '{"name":"melon"}',
            "--resource-type",
            "xhr,fetch",
            "--allow-origin",
            self.base,
        )
        intercepted = self.js(
            "fetch('/rows').then(async r=>[await r.json(),r.headers.get('Access-Control-Allow-Origin')])"
        )
        self.assertEqual(intercepted, [{"name": "melon"}, self.base])
        self.cmd("network", "unroute", url)
        self.cmd("network", "route", url, "--abort")
        self.assertTrue(self.js("fetch('/rows').then(()=>false,()=>true)"))
        self.assertEqual(self.server.reads, start)
        self.cmd("network", "unroute")
        self.assertEqual(self.js(fetch), ROWS)
        self.assertEqual(self.server.reads, start + 1)

    def test_network_request_details_and_har(self):
        self.cmd("open", self.base)
        self.cmd("network", "requests", "--clear")
        self.assertEqual(self.cmd("network", "requests")["requests"], [])
        self.cmd("network", "har", "start", "--content", "text")
        self.assertEqual(self.js("fetch('/rows').then(r=>r.json())"), ROWS)
        (request,) = self.cmd(
            "network",
            "requests",
            "--filter",
            "/rows",
            "--type",
            "fetch",
            "--method",
            "GET",
            "--status",
            "2xx",
        )["requests"]
        self.assertEqual(request["url"], self.base + "/rows")
        self.assertEqual(
            self.cmd("network", "requests", "--status", "4xx")["requests"], []
        )
        detail = self.cmd("network", "request", request["requestId"])
        self.assertEqual(json.loads(detail["responseBody"]), ROWS)
        path = self.root / "requests.har"
        self.cmd("network", "har", "stop", path)
        (entry,) = json.loads(path.read_text())["log"]["entries"]
        self.assertEqual(entry["request"]["url"], request["url"])
        self.assertEqual(entry["response"]["status"], 200)
        self.assertEqual(json.loads(entry["response"]["content"]["text"]), ROWS)

    def test_trace_and_profiler(self):
        self.cmd("open", self.base)
        for op in ("trace", "profiler"):
            with self.subTest(op=op):
                path = self.root / f"{op}.json"
                self.cmd(op, "start")
                self.js(f"performance.mark('fruit-{op}');true")
                self.cmd("click", "#run")
                self.cmd(op, "stop", path)
                events = json.loads(path.read_text())["traceEvents"]
                names = {e["name"] for e in events}
                self.assertIn(f"fruit-{op}", names)
                self.assertIn("EventDispatch", names)

    def test_screenshot_annotations_pixel_diff_and_pdf(self):
        self.cmd("open", self.base)
        self.cmd("set", "viewport", "480", "320", "1")
        baseline = self.root / "plain.png"
        annotated = self.root / "annotated fruit.png"
        delta = self.root / "diff.png"
        self.cmd("screenshot", baseline)
        labels = self.cmd("screenshot", annotated, "--annotate")["annotations"]
        run = next(label for label in labels if label.get("name") == "Run")
        self.assertEqual(run["role"], "button")
        self.assertGreater(run["box"]["width"], 0)
        self.assertNotEqual(baseline.read_bytes(), annotated.read_bytes())
        diff = ("diff", "screenshot", "--baseline", baseline, "--output", delta)
        self.assertEqual(self.cmd(*diff)["differentPixels"], 0)
        self.cmd("click", "@" + run["ref"])
        self.assertGreater(self.cmd(*diff)["differentPixels"], 480 * 320 // 2)
        for image in (baseline, annotated, delta):
            self.assertTrue(image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        pdf = self.root / "fruit.pdf"
        self.cmd("pdf", pdf)
        data = pdf.read_bytes()
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertIn(b"/Title (Test room)", data)
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))

    def test_record_restart_and_contact_sheet(self):
        self.cmd("open", self.base)
        self.cmd("set", "viewport", "480", "320", "1")
        webm, mp4 = self.root / "fruit.webm", self.root / "second.mp4"
        started = self.cmd(
            "record", "start", webm, "--fps", "15", "--cursor", "--contact-sheet"
        )
        animate = (
            "document.body.animate({background:['navy','orange']},350)"
            ".finished.then(()=>true)"
        )
        self.js(animate)
        self.cmd("record", "restart", mp4, "--fps", "15")
        self.js(animate)
        self.cmd("record", "stop")
        self.assertTrue(
            Path(started["contactSheetPath"]).read_bytes().startswith(b"\x89PNG")
        )
        for video, codec in ((webm, "vp8"), (mp4, "h264")):
            (stream,) = self.execute(
                "ffprobe",
                "-v",
                "error",
                "-count_frames",
                "-show_entries",
                "stream=codec_name,width,height,nb_read_frames",
                "-of",
                "json",
                video,
            )["streams"]
            self.assertEqual(stream["codec_name"], codec)
            self.assertEqual((stream["width"], stream["height"]), (480, 320))
            self.assertGreater(int(stream["nb_read_frames"]), 1)

    def test_live_stream(self):
        self.cmd("open", self.base)
        self.cmd("stream", "disable")
        self.assertFalse(self.cmd("stream", "status")["enabled"])
        port = self.cmd("stream", "enable")["port"]
        self.assertEqual(self.cmd("stream", "status")["port"], port)
        frame = self.execute(
            "node",
            "-e",
            """
            const s = new WebSocket(process.argv[1]);
            s.onmessage = event => {
                const message = JSON.parse(event.data);
                if (message.type === 'frame') {
                    console.log(event.data);
                    s.close();
                }
            };
        """,
            f"ws://127.0.0.1:{port}/?pacing=ack&maxFps=10",
        )
        jpeg = base64.b64decode(frame["data"], validate=True)
        self.assertTrue(jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"))
        self.cmd("stream", "disable")
        self.assertIsNone(self.cmd("stream", "status")["port"])

    def test_webmcp(self):
        self.cmd("open", self.base + "/tools")
        tools = self.cmd("webmcp", "list")["tools"]
        lookup = next(t for t in tools if t["name"] == "lookup")
        self.assertEqual(lookup["origin"], self.base)
        self.assertIn("term", lookup["inputSchema"]["properties"])
        result = self.cmd(
            "webmcp",
            "invoke",
            "lookup",
            '{"term":"kiwi"}',
            "--frame",
            lookup["frameId"],
        )
        self.assertEqual(result["output"]["content"][0]["text"], "KIWI")
        task = self.cmd(
            "webmcp", "invoke", "lookup", "--params", '{"term":"lime"}', "--detach"
        )
        done = self.cmd("webmcp", "result", task["invocationId"])
        self.assertEqual(done["output"]["content"][0]["text"], "LIME")
        waiting = self.cmd("webmcp", "invoke", "slow", "{}", "--detach")["invocationId"]
        self.cmd("webmcp", "cancel", waiting)
        self.assertEqual(self.cmd("webmcp", "result", waiting)["status"], "canceled")

    def test_react(self):
        self.cmd("--enable", "react-devtools", "open", self.base + "/fruit")
        self.cmd("wait", "button")
        tree = self.cmd("react", "tree")["tree"]
        fiber = re.search(r"(?m)^\d+ (\d+) \d+ Fruit$", tree)
        self.assertIsNotNone(fiber, tree)
        self.assertIn('label: "berry"', self.cmd("react", "inspect", fiber[1])["text"])
        self.assertIn("1 static", self.cmd("react", "suspense")["report"])
        self.cmd("react", "renders", "start")
        self.cmd("click", "button")
        self.assertEqual(self.cmd("get", "text", "button")["text"], "berry1")
        report = self.cmd("react", "renders", "stop")["report"]
        self.assertIn("Fruit", report)
        self.assertIn("0 -> 1", report)

    def test_vitals_and_a11y(self):
        self.cmd("open", self.base)
        audit = self.cmd("a11y", "--tags", "wcag2a", "--selector", "body")
        unnamed = next(v for v in audit["violations"] if v["id"] == "button-name")
        self.assertIn("#bad", unnamed["nodes"][0]["target"])
        metrics = self.cmd("vitals")
        self.assertEqual(metrics["url"], self.base + "/")
        self.assertGreater(metrics["fcp"], 0)
        self.assertGreaterEqual(metrics["ttfb"], 0)
        self.assertGreaterEqual(metrics["cls"]["score"], 0)
        self.assertEqual(metrics["lcp"]["element"], "h1")

    def test_console_and_errors(self):
        self.cmd("open", self.base)
        self.js(
            "console.warn('ripe fruit');setTimeout(()=>{throw Error('overripe')},0)"
        )
        self.assertIn(
            "ripe fruit", [m["text"] for m in self.cmd("console")["messages"]]
        )
        self.assertTrue(
            any("overripe" in e["text"] for e in self.cmd("errors")["errors"])
        )
        self.cmd("console", "--clear")
        self.cmd("errors", "--clear")
        self.assertEqual(self.cmd("console")["messages"], [])
        self.assertEqual(self.cmd("errors")["errors"], [])

    def test_read_only_flow(self):
        self.cmd("--capture", "flow", "open", self.base)
        self.cmd("click", "#run")
        self.cmd("wait", "--text", "berry")
        steps = self.cmd("flow", "steps")["steps"]
        click = next(s for s in steps if s["command"] == "click #run")
        self.assertTrue(click["ok"])
        self.assertEqual(click["requests"], 1)
        saved = self.cmd("flow", "save", "fruit", "--description", "Read fruit data")
        self.assertEqual(saved["writes"], [])
        (request,) = saved["requests"]
        self.assertEqual(
            (request["method"], request["url"]), ("GET", self.base + "/rows")
        )
        self.assertEqual(self.cmd("flow", "list")["flows"][0]["name"], "fruit")
        before = self.server.reads
        replay = self.cmd(
            "flow",
            "run",
            "fruit",
            "--where",
            "name=pear",
            "--fields",
            "name",
            "--limit",
            "1",
        )
        self.assertTrue(replay["verified"])
        self.assertEqual(self.server.reads, before + 1)
        self.assertEqual(replay["data"]["items"], [{"name": "pear"}])


if __name__ == "__main__":
    unittest.main()
