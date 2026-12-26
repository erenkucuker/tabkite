import csv
import ctypes as c
import json
import os
import re
import resource
import subprocess as sp
import time
import uuid
from pathlib import Path
from threading import Event, Thread

import tiktoken

ENC = tiktoken.get_encoding("o200k_base")
NAMES = ["tabkite", "dormer", "agent-browser"]
TK, D, AB = NAMES


def tokens(text):
    return len(ENC.encode_ordinary(text.strip()))


def need(condition, msg):
    if not condition:
        raise ValueError(msg)


def env(name):
    config = Path("agent.json").resolve()
    if not config.exists():
        config.write_text("{}")
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("AGENT_BROWSER_")},
        "AGENT_BROWSER_SESSION": name,
        "AGENT_BROWSER_AUTO_CONNECT": "false",
        "AGENT_BROWSER_CONFIG": str(config),
        "AGENT_BROWSER_NO_VERSION_CHECK": "1",
        "NO_COLOR": "1",
    }


def cli_cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (r.ru_utime + r.ru_stime) * 1000


class Browser:
    def __init__(self, name):
        self.name = name
        self.session = "tsb" + uuid.uuid4().hex[:10]
        self.env = env(self.session)
        self.cli_ms = 0
        self.tab = 0

    def cmd(self, *args):
        prefix = [self.name]
        if self.name == TK:
            prefix += ["--session", self.session, "--tab", str(self.tab)]
        a = cli_cpu()
        r = sp.run(
            [*prefix, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=37,
            check=False,
        )
        self.cli_ms += cli_cpu() - a
        need(not r.returncode, (r.stderr or r.stdout or "CLI failed")[:240])
        return r.stdout.strip()

    def __enter__(self):
        before = pids()
        if self.name == D:
            self.proc = sp.Popen(
                ["dormer", "session"], text=True, stdin=sp.PIPE, stdout=sp.PIPE
            )
            root = self.proc.pid
        try:
            if self.name == AB:
                self.cmd("--no-auto-connect", "open", "about:blank")
                info = json.loads(self.cmd("session", "info", "--json"))["data"]
                need(info["runtime"]["browserLaunched"], "not an owned Chrome")
                root = info["pid"]
                self.cmd("set", "viewport", "1280", "720", "2")
            else:
                self.open("about:blank", new=True)
                if self.name == TK:
                    roots = [
                        pid
                        for pid in pids() - before
                        if procname(pid) == "tabkite"
                        and any(
                            procname(child) in ("dormer", "tabkite-dormer")
                            for child in children(pid)
                        )
                    ]
                    need(len(roots) == 1, f"ambiguous Tabkite process {roots}")
                    root = roots[0]
            self.meter = Meter(self, root, before)
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        if self.name == D:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        elif self.name == AB:
            self.cmd("close")
        else:
            sp.run(
                ["tabkite", "--session", self.session, "close"],
                capture_output=True,
                timeout=20,
                check=True,
            )
            (Path.home() / ".tabkite" / f"{self.session}.lock").unlink(missing_ok=True)

    def __exit__(self, *args):
        self.close()

    def d(self, op, **kw):
        self.proc.stdin.write(
            json.dumps(
                {"name": "preview_" + op, "arguments": dict(kw, tabId=str(self.tab))}
            )
            + "\n"
        )
        self.proc.stdin.flush()
        line = self.proc.stdout.readline().strip()
        data = json.loads(line)
        need("error" not in data, data.get("error"))
        return line, data

    def open(self, url, new=False):
        if self.name == D:
            if new:
                return self.d(
                    "open",
                    url=url,
                    offscreen=True,
                    backend="wk",
                    width=1280,
                    height=720,
                )[0]
            return self.d("navigate", url=url)[0]
        if self.name == AB and new:
            return self.cmd("tab", "new", url)
        return self.cmd("open", url)

    def snapshot(self, mode="interactive"):
        if self.name == D:
            return self.d("snapshot")[0]
        args = {
            "interactive": ["-i"],
            "delta": ["-i", "--delta"],
            "full": ["-c"] if self.name == AB else [],
        }
        return self.cmd("snapshot", *args[mode])

    def text(self, selector="body"):
        if self.name == TK:
            return self.cmd("text", selector)
        if self.name == AB:
            return self.cmd("get", "text", selector)
        return self.d(
            "evaluate",
            expression=f'document.querySelector({json.dumps(selector)})?.innerText || ""',
        )[1]["value"]

    def act(self, ref, value=None):
        if self.name == D:
            kw = (
                {"action": "click"}
                if value is None
                else {"action": "type", "text": value, "clear": True}
            )
            return self.d("act", locator=ref, **kw)[0]
        return self.cmd("click", ref) if value is None else self.cmd("fill", ref, value)

    def refs(self, s):
        if self.name == D:
            return {
                el["name"]: el["locator"] for el in json.loads(s)["interactiveElements"]
            }
        if self.name == TK:
            refs = {}
            for line in s.splitlines():
                if line.startswith("  "):
                    fields = next(csv.reader([line[2:]], escapechar="\\"))
                else:
                    fields = (line,)
                for value in fields:
                    match = re.fullmatch(r"(@e\d+) \S+ (.+)", value)
                    if match:
                        refs[match[2]] = match[1]
            return refs
        return {
            label: "@" + ref
            for label, ref in re.findall(r'"([^"\n]+)" \[[^\]\n]*?ref=(e\d+)\]', s)
        }

    def target(self, s, name):
        r = self.refs(s)
        need(name in r, "missing ref: " + name)
        return r[name]

    def visible(self, s):
        return json.loads(s)["visibleText"] if self.name == D else s


# macOS proc_pid_rusage v2: user/system Mach ticks and physical footprint bytes.
lib = c.CDLL(None, use_errno=True)
tb = (c.c_uint32 * 2)()
lib.mach_timebase_info(tb)
tick = tb[0] / tb[1] / 1e6


def pids():
    buf = (c.c_int * 32768)()
    n = lib.proc_listallpids(buf, c.sizeof(buf))
    need(0 < n < len(buf), "pid list unavailable")
    return set(buf[:n])


def procname(pid):
    buf = c.create_string_buffer(4096)
    return (
        os.path.basename(os.fsdecode(buf.value))
        if lib.proc_pidpath(pid, buf, len(buf)) > 0
        else ""
    )


def children(pid):
    buf = (c.c_int * 4096)()
    n = lib.proc_listchildpids(pid, buf, c.sizeof(buf))
    return set(buf[: max(0, n)])


class Meter:
    def __init__(self, browser, root, before):
        self.browser = browser
        self.root = root
        self.seen = before
        self.ids = {root: browser.name}
        self.cpu = {}
        self.fixed = False

    def sample(self):
        if not self.fixed:
            if self.browser.name != AB:
                live = pids()
                for pid in live - self.seen:
                    name = procname(pid)
                    if name.startswith("com.apple.WebKit."):
                        self.ids[pid] = name
                    if name:
                        self.seen.add(pid)
            stack = [self.root]
            while stack:
                for pid in children(stack.pop()):
                    if not pid:
                        continue
                    if pid not in self.ids:
                        self.ids[pid] = procname(pid)
                    stack.append(pid)
        mem = 0
        count = 0
        web = 0
        for pid, name in list(self.ids.items()):
            b = (c.c_uint64 * 20)()
            if lib.proc_pid_rusage(pid, 2, c.byref(b)):
                del self.ids[pid]
                continue
            self.cpu[pid] = (b[2] + b[3]) * tick
            mem += b[9]
            count += 1
            web += "WebContent" in name or "Renderer" in name
        need(self.root in self.ids, "session exited")
        return time.monotonic(), sum(self.cpu.values()), mem / 1e6, count, web

    def measure(self, fn):
        samples = []
        done = Event()
        initial = self.sample()
        cli = self.browser.cli_ms

        def sample_loop():
            while not done.wait(0.10):
                samples.append(self.sample())

        t = Thread(target=sample_loop)
        t.start()
        try:
            out = fn()
        finally:
            done.set()
            t.join()
        end = self.sample()
        wall = (end[0] - initial[0]) * 1000
        cpu = end[1] - initial[1] + self.browser.cli_ms - cli
        need(end[4] > 0 and end[3] >= 4, f"missing helpers: {self.ids}")
        return out, {
            "ms": round(wall, 1),
            "cpu_ms": round(cpu, 1),
            "cpu_pct": round(100 * cpu / wall, 2),
            "mb": round(end[2], 2),
            "peak": round(max(s[2] for s in [initial, *samples, end]), 2),
            "processes": end[3],
            "renderers": end[4],
        }
