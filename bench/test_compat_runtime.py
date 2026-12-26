"""Offline runtime checks with installed Chrome for Testing, OpenSSL and tabkite."""

import json
import shutil
import ssl
import subprocess
import sys
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from test_compat_core import Sandbox

PAGE = b"""<!doctype html><title>Runtime</title><link rel=icon href=data:,>
<script>window.atParse = window.boot || ''</script><h1>Local landing</h1>"""
OFFLINE_ARGS = (
    "--disable-background-networking,--disable-component-update,--disable-sync,"
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"
)
# Discover only the browser created by the owner session, never a default port.
PROVIDER = """import json, sys
from http.client import HTTPConnection
from urllib.parse import urlsplit
request = json.load(sys.stdin)
assert request["type"] == "browser.launch"
port, mode = sys.argv[1:]
direct = mode == "page"
browser = HTTPConnection("127.0.0.1", int(port), timeout=3)
browser.request("GET", "/json/list" if direct else "/json/version")
info = json.load(browser.getresponse())
if direct:
    info, = [t for t in info if t["type"] == "page" and t["title"] == "Runtime"]
url = info["webSocketDebuggerUrl"]
assert urlsplit(url).netloc == "127.0.0.1:" + port
print(json.dumps({"protocol": request["protocol"], "success": True,
                  "data": {"cdpUrl": url, "directPage": direct}}))
"""


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.hits.append((self.path, self.headers))
        if self.path in ("/redirect", "/cross"):
            target = (
                "/landing"
                if self.path == "/redirect"
                else f"http://localhost:{self.server.server_port}/other"
            )
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


class Proxy(BaseHTTPRequestHandler):
    """Forward HTTP only to our own origin, never resolve arbitrary destinations."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        target = urlsplit(self.path)
        if target.scheme != "http" or target.netloc != f"127.0.0.1:{self.server.port}":
            return self.send_error(403)
        origin = HTTPConnection("127.0.0.1", self.server.port, timeout=3)
        try:
            origin.request("GET", target.path, headers={"Via": "1.1 loopback"})
            reply = origin.getresponse()
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.getheader("Content-Type"))
            self.end_headers()
            self.wfile.write(reply.read())
        finally:
            origin.close()


class Runtime(Sandbox):
    @classmethod
    def setUpClass(cls):
        browsers = Path.home() / ".agent-browser" / "browsers"
        chrome = next(
            browsers.glob(
                "chrome-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
            ),
            None,
        )
        cls.chrome = (
            chrome or shutil.which("chrome-for-testing") or shutil.which("chromium")
        )
        if not cls.chrome:
            raise RuntimeError("Install Chrome for Testing or put chromium on PATH")

    def setUp(self):
        super().setUp()
        self.env["AGENT_BROWSER_EXECUTABLE_PATH"] = str(self.chrome)
        self.addCleanup(self.cli, "close")

    def serve(self, handler, context=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        server.hits = []
        if context:
            server.socket = context.wrap_socket(server.socket, server_side=True)
        Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def js(self, expression, *flags):
        return self.cli(*flags, "eval", expression)["result"]


class TLS(Runtime):
    def tls_origin(self):
        # A one-test CA and an IP-only leaf let us check hostname verification too.
        config = self.root / "cert.cnf"
        config.write_text("""[req]
        distinguished_name = dn
        [dn]
        [ca]
        basicConstraints = critical,CA:TRUE
        keyUsage = critical,keyCertSign
        [leaf]
        basicConstraints = critical,CA:FALSE
        subjectAltName = IP:127.0.0.1
        extendedKeyUsage = serverAuth
        """)

        def openssl(*args):
            subprocess.run(
                ["openssl", *args],
                cwd=self.root,
                env=self.env,
                capture_output=True,
                check=True,
                timeout=5,
            )

        req = ("req", "-new", "-newkey", "rsa:2048", "-nodes", "-config", config)
        openssl(
            *req,
            "-x509",
            "-days",
            "1",
            "-extensions",
            "ca",
            "-subj",
            "/CN=Bench CA",
            "-keyout",
            "ca.key",
            "-out",
            "ca.pem",
        )
        openssl(
            *req, "-subj", "/CN=127.0.0.1", "-keyout", "leaf.key", "-out", "leaf.csr"
        )
        openssl(
            "x509",
            "-req",
            "-in",
            "leaf.csr",
            "-CA",
            "ca.pem",
            "-CAkey",
            "ca.key",
            "-set_serial",
            "2",
            "-days",
            "1",
            "-extfile",
            config,
            "-extensions",
            "leaf",
            "-out",
            "leaf.pem",
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.root / "leaf.pem", self.root / "leaf.key")
        server = self.serve(Origin, context)
        return f"https://127.0.0.1:{server.server_port}/landing", str(
            self.root / "ca.pem"
        )

    def test_tls_read_trust_scope(self):
        url, ca = self.tls_origin()
        self.env["AGENT_BROWSER_ALLOWED_DOMAINS"] = "127.0.0.1,localhost"
        for args in [(), ("--use-system-ca",)]:
            failure = self.cli(*args, "read", url, "--raw", status=1)
            self.assertRegex(failure["error"], "(?i)certificate|tls")
        for args in [("--ca-cert", ca), ()]:
            body = self.cli(*args, "read", url, "--raw")["content"]
            self.assertIn("Local landing", body)
        wrong_host = url.replace("127.0.0.1", "localhost")
        failure = self.cli("read", wrong_host, "--raw", status=1)
        self.assertRegex(failure["error"], "(?i)certificate|name")
        failure = self.cli("--no-ca-cert", "read", url, "--raw", status=1)
        self.assertRegex(failure["error"], "(?i)certificate|tls")

    def test_tls_browser(self):
        url, ca = self.tls_origin()
        failure = self.cli("open", url, status=1)
        self.assertIn("ERR_CERT_AUTHORITY_INVALID", failure["error"])
        if sys.platform == "darwin":
            failed = self.cli("--ca-cert", ca, "open", url, status=1)
            self.assertRegex(failed["error"], "(?i)linux|macos")
            self.cli("close")
        self.cli("--ignore-https-errors", "open", url)
        self.assertEqual(self.cli("get", "text", "h1")["text"], "Local landing")


class Launch(Runtime):
    def setUp(self):
        super().setUp()
        self.origin = self.serve(Origin)
        self.base = f"http://127.0.0.1:{self.origin.server_port}"

    def test_redirect_domain_policy(self):
        # Same server, two hostnames. A redirect denial must happen before sending.
        local = self.base + "/redirect"
        cross = self.base + "/cross"
        self.assertIn("Local landing", self.cli("read", local, "--raw")["content"])
        self.assertEqual(self.cli("open", local)["url"], self.base + "/landing")
        fetch = "fetch('/cross').then(()=>'loaded', ()=>'blocked')"
        self.assertEqual(self.js(fetch), "blocked")
        for command in ("read", "open"):
            result = self.cli(command, cross, status=1)
            self.assertRegex(result["error"], "(?i)domain|blocked")
        paths = [path for path, _ in self.origin.hits]
        self.assertGreaterEqual(paths.count("/cross"), 3)
        self.assertNotIn("/other", paths)
        self.cli("close")
        self.env["AGENT_BROWSER_ALLOWED_DOMAINS"] += ",localhost"
        self.assertIn("Local landing", self.cli("read", cross, "--raw")["content"])
        headers = json.dumps({"X-Local": "initial"})
        opened = self.cli("--headers", headers, "open", cross)
        self.assertEqual(
            opened["url"], f"http://localhost:{self.origin.server_port}/other"
        )
        sent = dict(self.origin.hits)
        self.assertEqual(sent["/cross"]["X-Local"], "initial")
        self.assertNotIn("X-Local", sent["/other"])

    def test_proxy_and_bypass(self):
        del self.env["AGENT_BROWSER_ALLOWED_DOMAINS"]
        proxy = self.serve(Proxy)
        proxy.port = self.origin.server_port
        # Chromium bypasses loopback implicitly; subtract that rule before testing bypass.
        flags = (
            "--args",
            OFFLINE_ARGS,
            "--proxy",
            f"http://127.0.0.1:{proxy.server_port}/",
            "--proxy-bypass",
            "<-loopback>,localhost",
        )
        self.cli(*flags, "open", self.base + "/via")
        self.assertEqual(self.cli(*flags, "get", "title")["title"], "Runtime")
        direct = self.base.replace("127.0.0.1", "localhost") + "/direct"
        self.cli(*flags, "open", direct)
        self.assertEqual(self.cli(*flags, "get", "title")["title"], "Runtime")
        headers = dict(self.origin.hits)
        self.assertEqual(headers["/via"].get("Via"), "1.1 loopback")
        self.assertNotIn("Via", headers["/direct"])

    def test_config_precedence(self):
        home = self.root / ".agent-browser"
        home.mkdir(exist_ok=True)
        (home / "config.json").write_text(
            json.dumps({"userAgent": "Home", "colorScheme": "dark"})
        )
        project = self.root / "agent-browser.json"
        project.write_text(json.dumps({"userAgent": "Project"}))
        custom = self.root / "custom.json"
        custom.write_text(json.dumps({"userAgent": "Custom", "colorScheme": "light"}))

        def check(ua, dark, *flags):
            self.cli(*flags, "open", self.base + "/" + ua)
            self.assertEqual(dict(self.origin.hits)["/" + ua]["User-Agent"], ua)
            # Apply the same flags to inspection: each CLI invocation resolves settings.
            query = "[navigator.userAgent,matchMedia('(prefers-color-scheme:dark)').matches]"
            self.assertEqual(self.js(query, *flags), [ua, dark])

        check("Project", True)
        self.env["AGENT_BROWSER_USER_AGENT"] = "Environment"
        check("Environment", True)
        check("Flag", True, "--user-agent", "Flag")
        del self.env["AGENT_BROWSER_USER_AGENT"]
        check("Custom", False, "--config", str(custom))

    def test_project_and_trusted_startup_files(self):
        del self.env["AGENT_BROWSER_ALLOWED_DOMAINS"]
        self.env["AGENT_BROWSER_ARGS"] = OFFLINE_ARGS
        scripts, extensions = [], []
        for tag in ("first", "second"):
            script = self.root / (tag + ".js")
            script.write_text(f"window.boot = (window.boot || '') + '{tag}'")
            scripts.append(str(script))
            ext = self.root / tag
            ext.mkdir()
            manifest = {
                "manifest_version": 3,
                "name": tag,
                "version": "1.0",
                "content_scripts": [
                    {
                        "matches": ["http://127.0.0.1/*"],
                        "run_at": "document_end",
                        "js": ["mark.js"],
                    }
                ],
            }
            (ext / "manifest.json").write_text(json.dumps(manifest))
            (ext / "mark.js").write_text(f"document.documentElement.dataset.{tag}='on'")
            extensions.append(str(ext))
        project = self.root / "agent-browser.json"
        project.write_text(
            json.dumps({"extensions": extensions, "initScripts": scripts})
        )
        self.cli("open", self.base)
        state = (
            "[atParse, document.documentElement.dataset.first,"
            "document.documentElement.dataset.second, sessionStorage.marker]"
        )
        self.assertEqual(self.js(state), ["", None, None, None])
        self.env["AGENT_BROWSER_CONFIG"] = str(project)
        self.cli("open", self.base)
        self.js("sessionStorage.marker='present'")
        self.cli("reload")
        self.assertEqual(self.js(state), ["firstsecond", "on", "on", "present"])
        self.cli("--relaunch", "open", self.base)
        self.assertEqual(self.js(state), ["firstsecond", "on", "on", None])
        del self.env["AGENT_BROWSER_CONFIG"]
        self.env["AGENT_BROWSER_INIT_SCRIPTS"] = ",".join(reversed(scripts))
        self.env["AGENT_BROWSER_EXTENSIONS"] = ",".join(extensions)
        self.cli("open", self.base)
        self.assertEqual(self.js(state), ["secondfirst", "on", "on", None])

    def plugin_config(self, capability, source, *args):
        plugin = self.root / "plugin.py"
        plugin.write_text(source)
        config = self.root / "owned.json"
        entry = {
            "name": "owned",
            "command": sys.executable,
            "args": [str(plugin), *args],
            "capabilities": [capability],
        }
        config.write_text(json.dumps({"plugins": [entry]}))
        return str(config)

    def test_launch_mutation(self):
        del self.env["AGENT_BROWSER_ALLOWED_DOMAINS"]
        self.env["AGENT_BROWSER_ARGS"] = OFFLINE_ARGS
        self.env["AGENT_BROWSER_CONFIG"] = self.plugin_config(
            "launch.mutate",
            """import json, sys
request = json.load(sys.stdin)
assert request["type"] == "launch.mutate"
print(json.dumps({"protocol": request["protocol"], "success": True,
                  "data": {"initScripts": ["window.boot = 'from plugin'"]}}))
""",
        )
        self.cli("open", self.base)
        self.assertEqual(self.js("atParse"), "from plugin")

    def test_local_provider(self):
        del self.env["AGENT_BROWSER_ALLOWED_DOMAINS"]
        self.env["AGENT_BROWSER_ARGS"] = OFFLINE_ARGS
        self.cli("open", self.base)
        endpoint = urlsplit(self.cli("get", "cdp-url")["cdpUrl"])
        self.assertEqual(endpoint.hostname, "127.0.0.1")
        other = ("--session", self.session + "p")
        for mode in ("browser", "page"):
            with self.subTest(mode=mode):
                config = self.plugin_config(
                    "browser.provider", PROVIDER, str(endpoint.port), mode
                )
                flags = (*other, "--config", config, "--provider", "owned")
                try:
                    self.cli(
                        *flags, "eval", f"console.log('via {mode}');window.via='{mode}'"
                    )
                    self.assertEqual(self.js("window.via"), mode)
                    messages = self.cli(*flags, "console")["messages"]
                    self.assertIn("via " + mode, [m["text"] for m in messages])
                finally:
                    self.cli(*other, "close")
                # Detaching must not discard the page or close its browser.
                self.assertEqual(self.js("window.via"), mode)


if __name__ == "__main__":
    unittest.main()
