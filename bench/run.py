"""In a fresh temporary working directory:
pnpm add --ignore-scripts react@18.3.1 react-dom@18.3.1
uv run --with tiktoken==0.14.0 /path/to/bench/run.py local scale sites soak
Each JSON line is one measurement. 'sites' reads live public URLs; 'soak' takes 5 minutes.
'idle' compares the bundled worker to stock Dormer on PATH, standalone and via Tabkite.
"""

import contextlib
import json
import os
import re
import statistics
import subprocess as sp
import sys
import time
import uuid

from drivers import AB, NAMES, TK, Browser, D, env, need, tokens
from pages import serve


def log(test, tool, **data):
    print(
        json.dumps(dict(test=test, tool=tool, **data), ensure_ascii=False), flush=True
    )


def run(test, tool, fn, *args):
    try:
        result = fn(*args)
    except (ValueError, OSError, sp.SubprocessError) as e:
        log(test, tool, ok=False, error=str(e)[:260])
    else:
        log(test, tool, ok=True, **result)


def scale(name, base, *, quick=False, stock=False):
    label = "tabkite-stock" if stock else name
    checkpoints = (1, 5) if quick else (1, 5, 10, 20)
    browser = Browser(name)
    if quick and name == TK:
        if stock:
            browser.env["TABKITE_DORMER"] = D
        else:
            browser.env.pop("TABKITE_DORMER", None)
    with browser as b:
        if quick and name == TK:
            worker = D if stock else "tabkite-dormer"
            b.meter.sample()
            need(worker in b.meter.ids.values(), f"missing worker: {worker}")
        for i in range(checkpoints[-1]):
            b.tab = i
            b.open(base + f"/dash?tab={i}", new=i != 0)
            need("Sample 59" in b.text("main"), "dashboard failed to render")
            if i + 1 not in checkpoints:
                continue
            if name == AB:
                need(
                    json.loads(b.cmd("session", "info", "--json"))["data"]["runtime"][
                        "pageCount"
                    ]
                    == i + 1,
                    "incorrect tab count",
                )
            time.sleep(1 if quick else 3)
            for trial in range(3 if quick else 1):
                _, idle = b.meter.measure(lambda: time.sleep(1 if quick else 3))
                if name != AB:
                    need(
                        idle["renderers"] == i + 1,
                        "unexpected WebKit process count; isolate this run",
                    )
                log(
                    "idle" if quick else "scale", label, tabs=i + 1, trial=trial, **idle
                )
            if not i:

                def ten():
                    for _ in range(10):
                        b.act(b.target(b.snapshot(), "Run"))

                b.act(b.target(b.snapshot(), "Run"))
                need(b.text("h1") == "Count 1", "trusted click failed")
                for j in range(3):
                    _, metrics = b.meter.measure(ten)
                    need(
                        b.text("h1") == f"Count {11 + 10 * j}", "incorrect click count"
                    )
                    log("speed", label, round=j, **metrics)
        return {"tabs": checkpoints[-1]}


def checkout(b, base):
    lines = [b.open(base + "/shop")]
    refs = {}
    for label in ["Add Mouse", "Add Keyboard", "View cart", "Confirm order"]:
        snap = b.snapshot("delta")
        lines.append(snap)
        refs.update(b.refs(snap))
        need(label in refs, "missing " + label)
        lines.append(b.act(refs[label]))
    lines.append(b.snapshot("full"))
    text = b.visible(lines[-1])
    need(
        "Confirmed" in text and "Mouse, Keyboard, total $22" in text,
        "checkout mismatch",
    )
    return {"tokens": sum(map(tokens, lines)), "steps": list(map(tokens, lines))}


def form(b, base):
    b.open(base + "/form")
    s = b.snapshot()
    b.act(b.target(s, "Name"), "Ada")
    b.act(b.target(s, "Save"))
    need(b.text("output") == "Saved Ada", "failed to submit form")
    return {}


def nested(b, base, kind):
    b.open(base + "/" + kind)
    s = b.snapshot()
    b.act(b.target(s, "Inside " + kind))
    need(
        b.text("output") == kind.title() + " accepted",
        "control did not receive trusted click",
    )
    return {}


def mcp(name, base):
    session = "tsm" + uuid.uuid4().hex[:8]
    e = env(session)
    p = sp.Popen([name, "mcp"], env=e, stdin=sp.PIPE, stdout=sp.PIPE, text=True)

    def rpc(method, params):
        p.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            + "\n"
        )
        p.stdin.flush()
        r = json.loads(p.stdout.readline())
        need("result" in r, str(r.get("error")))
        return r["result"]

    def call(op, url=None):
        if name == TK:
            tool = "tabkite"
            args = {"args": [op] + ([url] if url else [])}
        elif name == D:
            tool = "preview_" + op
            args = {"url": url, "offscreen": True} if url else {}
        else:
            tool = "agent_browser_" + op
            args = {"session": session}
            args.update({"url": url} if url else {})
        reply = rpc("tools/call", {"name": tool, "arguments": args})
        body = " ".join(item.get("text", "") for item in reply["content"])
        need(not reply.get("isError"), body[:200])
        return body

    try:
        hello = rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "bench", "version": "1"},
                "capabilities": {},
            },
        )
        p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        tools = rpc("tools/list", {})["tools"]
        need(tools, "no tools")
        call("open", base + "/form")
        s = call("snapshot")
        need("Save" in s and "Name" in s, "form absent")
        call("close")
        return {
            "version": hello["serverInfo"].get("version"),
            "tools": len(tools),
            "schema_tokens": tokens(json.dumps(tools, separators=(",", ":"))),
            "reply_tokens": tokens(s),
        }
    finally:
        p.stdin.close()
        p.wait(timeout=10)
        if name == AB:
            sp.run([AB, "close"], env=e, capture_output=True, timeout=12, check=False)


SITES = {
    "amazon": (
        "https://www.amazon.com/dp/0735211299",
        ["Atomic Habits", "James Clear"],
        r"\$\d+\.\d\d",
    ),
    "github": (
        "https://github.com/vercel-labs/agent-browser",
        ["agent-browser", "Browser automation CLI"],
        r"Apache-2\.0",
    ),
    "hn": ("https://news.ycombinator.com/", ["Hacker News", "comments"], r"\d+ points"),
    "wiki": (
        "https://en.wikipedia.org/wiki/Alan_Turing",
        ["Alan Turing", "mathematician"],
        r"1912",
    ),
    "reactlive": (
        "https://react.dev/learn/thinking-in-react",
        ["Thinking in React", "Step 1"],
        r"component hierarchy",
    ),
    "react": ("/react", ["Inventory dashboard", "2000 records"], r"Inspect SKU-1000"),
}


def site(name, key, base):
    url, terms, pattern = SITES[key]
    if url.startswith("/"):
        url = base + url
    with Browser(name) as b:
        _, load = b.meter.measure(lambda: b.open(url))
        time.sleep(2)
        (full, interactive), scan = b.meter.measure(
            lambda: (b.snapshot("full"), b.snapshot())
        )
        text = b.visible(full)
        success = all(t.lower() in text.lower() for t in terms) and bool(
            re.search(pattern, text, re.IGNORECASE)
        )
        _, idle = b.meter.measure(lambda: time.sleep(3))
        note = {}
        if key == "react" and success:
            try:
                b.act(b.target(interactive, "Next"))
                need("page 2" in b.text("output"), "React paging failed")
                b.act(b.target(b.snapshot(), "Filter SKU"), "1999")
                time.sleep(0.12)
                b.act(b.target(b.snapshot(), "Inspect SKU-1999"))
                need(
                    "Selected SKU-1999 in North" in b.text("aside"),
                    "React interaction failed",
                )
                note["interaction"] = True
            except (ValueError, sp.SubprocessError) as e:
                note.update(interaction=False, reason=str(e)[:180])
        if not success:
            note.update(
                missing=[t for t in terms if t.lower() not in text.lower()],
                pattern_found=bool(re.search(pattern, text, re.IGNORECASE)),
                blocked=bool(
                    re.search(
                        "captcha|robot check|not a robot|human verification|page not found",
                        text,
                        re.IGNORECASE,
                    )
                ),
            )
        return dict(
            content_ok=success,
            load=load,
            scan=scan,
            idle=idle,
            full=tokens(full),
            interactive=tokens(interactive),
            **note,
        )


def soak(base, seconds=300):
    # Separate ownership established sequentially before the shared steady-load window.
    with contextlib.ExitStack() as stack:
        browsers = []
        for name in NAMES:
            b = stack.enter_context(Browser(name))
            b.open(base + "/dash")
            if b.name != AB:
                need(
                    b.meter.sample()[4] == 1,
                    "overlapping WebKit sessions; rerun in isolation",
                )
                b.meter.fixed = True
            browsers.append(b)
        for b in browsers:
            for _ in range(10):
                b.act(b.target(b.snapshot(), "Run"))
            need(b.text("h1") == "Count 10", "warmup failed")
            need(b.meter.sample()[4] > 0, "missing warmed renderer")
        start = time.monotonic()
        cycles = 0
        history = {b.name: [] for b in browsers}
        while True:
            for b in browsers:
                b.act(b.target(b.snapshot(), "Run"))
            cycles += 1
            if cycles == 1 or cycles % 10 == 0:
                for b in browsers:
                    need(
                        b.text("h1") == f"Count {cycles + 10}",
                        b.name + " count mismatch",
                    )
                    _, _, mb, n, web = b.meter.sample()
                    need(web > 0, "missing renderer")
                    history[b.name].append(mb)
                    log(
                        "sample",
                        b.name,
                        seconds=round(time.monotonic() - start, 2),
                        cycles=cycles,
                        mb=round(mb, 2),
                        processes=n,
                    )
            if time.monotonic() - start >= seconds:
                break
            time.sleep(
                max(0, min(start + seconds, start + cycles * 0.5) - time.monotonic())
            )
        time.sleep(4)
        for b in browsers:
            need(b.text("h1") == f"Count {cycles + 10}", "final count mismatch")
            h = history[b.name]
            _, _, end, n, web = b.meter.sample()
            log(
                "soak",
                b.name,
                cycles=cycles,
                seconds=seconds,
                first=round(statistics.median(h[:6]), 2),
                last=round(statistics.median(h[-6:]), 2),
                peak=round(max(h), 2),
                after=round(end, 2),
                samples=len(h),
            )


if __name__ == "__main__":
    base = serve()
    for part in sys.argv[1:]:
        if part == "local":
            for name in NAMES:
                with Browser(name) as b:
                    run("shop", name, checkout, b, base)
                    run("form", name, form, b, base)
                    for kind in ("shadow", "frame"):
                        run(kind, name, nested, b, base, kind)
                run("mcp", name, mcp, name, base)
        elif part == "idle":
            scale(TK, base, quick=True, stock=True)
            for name in NAMES:
                scale(name, base, quick=True)
        elif part == "scale":
            for name in NAMES:
                run("scaling", name, scale, name, base)
        elif part == "soak":
            soak(base, int(os.environ.get("SOAK_SECONDS", "300")))
        elif part in SITES or part == "sites":
            for i, key in enumerate(SITES if part == "sites" else [part]):
                for name in NAMES[i % 3 :] + NAMES[: i % 3]:
                    run(key, name, site, name, key, base)
        else:
            raise SystemExit("choose local, idle, scale, sites, soak or site key")
