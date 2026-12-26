"""Native action checks against one disposable loopback origin and upload root."""

import json
import re
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from drivers import TK, Browser
from pages import PAGES, Handler

PAGE = """
<title>Actions</title>
<button id=run>Execute</button><button id=off disabled>Disabled</button>
<div style="position:relative;display:inline-block">
  <button id=covered>Covered</button>
  <span id=cover style="position:absolute;inset:0;background:black"></span>
</div>
<input id=field aria-label=Message value=seed>
<input id=tick type=checkbox aria-label=Active>
<input id=blocked type=checkbox onclick="event.preventDefault()">
<select id=size aria-label=Size><option value=s>Small</option>
 <option value=l>Extra&nbsp; Large</option><option value=x disabled>Unavailable</option></select>
<select id=colors multiple><option value=r>Red</option><option value=g>Green</option>
 <option value=b>Blue</option></select>
<input id=file type=file>
<div id=editor contenteditable=true></div>
<div id=box style="width:180px;height:100px;overflow:auto;scroll-behavior:smooth">
  <div style="width:2000px;height:2000px"></div>
</div>
<div style="height:3000px"></div><button id=last>Bottom</button>
<script>
window.log = [];
for (const event of ['click','dblclick','mouseover','keydown','keyup','input','change','wheel'])
  document.addEventListener(event, e => {
    log.push([e.type, e.target.id, e.isTrusted, e.key || '', !!e.shiftKey]);
    if (e.key === '!' && e.type === 'keydown') e.preventDefault();
  });
</script>
"""


class InteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = "/native-actions"
        PAGES[path] = PAGE
        cls.addClassCleanup(PAGES.pop, path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}{path}"
        root = TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        (Path(root.name) / "sample.txt").write_text("loopback upload")
        (Path(root.name) / "alias.txt").symlink_to("sample.txt")
        browser = Browser(TK)
        cls.cmd = browser.cmd
        cls.addClassCleanup(browser.close)
        cls.cmd("open", cls.url, "--upload-root", root.name)

    def setUp(self):
        self.cmd("open", self.url)

    def page(self, expression):
        return json.loads(self.cmd("eval", expression))

    def ref(self, name):
        row = next(
            line for line in self.cmd("snapshot", "-i").splitlines() if name in line
        )
        return re.search(r"@e\d+", row)[0]

    def test_pointer_dispatch(self):
        ref = self.ref("Execute")
        self.cmd("hover", ref)
        self.assertTrue(self.page("log.some(([e,id])=>e==='mouseover' && id==='run')"))
        self.cmd("click", ref)
        self.cmd("tap", "#run")
        self.cmd("dblclick", ref)
        self.assertEqual(
            self.page(
                "log.filter(([e,id,t])=>id==='run' && t && e.endsWith('click')).map(a=>a[0])"
            ),
            ["click", "click", "click", "click", "dblclick"],
        )

    def test_pointer_never_hits_cover_or_replacement(self):
        for target in ("#covered", self.ref("Covered")):
            with self.assertRaisesRegex(ValueError, "obscured"):
                self.cmd("click", target)
        for target in ("#off", self.ref("Disabled")):
            with self.assertRaisesRegex(ValueError, "(?i)disabled"):
                self.cmd("dblclick", target)
        ref = self.ref("Execute")
        self.cmd("eval", "run.replaceWith(run.cloneNode(true)), true")
        with self.assertRaisesRegex(ValueError, "(?i)stale"):
            self.cmd("tap", ref)
        self.assertFalse(self.page("log.some(([e])=>e==='click')"))

    def test_type_appends_fill_replaces(self):
        ref = self.ref("Message")
        self.cmd("type", ref, " plus")
        self.assertTrue(self.page("field.value==='seed plus'"))
        self.cmd("type", "#field", "--clear", "--", "--literal")
        self.assertTrue(self.page("field.value==='--literal'"))
        self.cmd("fill", ref, "O'Reilly")
        self.assertTrue(self.page('field.value==="O\'Reilly"'))
        self.cmd("fill", "#field", "")
        self.assertTrue(self.page("field.value===''"))

    def test_focus_keyboard_and_caret(self):
        self.cmd("focus", self.ref("Message"))
        self.assertTrue(self.page("document.activeElement===field"))
        self.cmd("press", "Control+a")
        self.cmd("keyboard", "type", "A!ç")
        self.assertTrue(self.page("field.value==='Aç'"))
        self.cmd("press", "Shift+ArrowLeft")
        self.assertIn(["keydown", "field", True, "ArrowLeft", True], self.page("log"))
        self.cmd("keyboard", "inserttext", "BC")
        self.assertTrue(self.page("field.value==='ABC'"))
        self.assertEqual(
            self.page("log.filter(a=>a[0]==='keydown').map(a=>a[3])"),
            ["a", "A", "!", "ç", "ArrowLeft"],
        )
        self.cmd("press", "Backspace")
        self.assertTrue(self.page("field.value==='AB'"))
        self.cmd("focus", "#editor")
        self.cmd("keyboard", "inserttext", "more")
        self.assertTrue(self.page("editor.textContent==='more'"))
        self.cmd("press", "Enter")
        self.assertIn(["keydown", "editor", True, "Enter", False], self.page("log"))

    def test_check_is_idempotent_and_verified(self):
        ref = self.ref("Active")
        self.cmd("check", ref)
        self.cmd("check", "#tick")
        self.assertTrue(self.page("tick.checked"))
        self.cmd("uncheck", "#tick")
        self.cmd("uncheck", ref)
        self.assertFalse(self.page("tick.checked"))
        self.assertEqual(
            self.page("log.filter(([e,id,t])=>e==='click' && id==='tick' && t).length"),
            2,
        )
        with self.assertRaisesRegex(ValueError, "checked state"):
            self.cmd("check", "#blocked")

    def test_select_validates_before_changing(self):
        self.cmd("select", self.ref("Size"), "--by", "label", "Extra Large")
        self.assertTrue(self.page("size.value==='l'"))
        self.cmd("select", "#size", "s", "--by", "value")
        with self.assertRaisesRegex(ValueError, "(?i)option"):
            self.cmd("select", "#size", "x")
        self.assertTrue(self.page("size.value==='s'"))
        self.cmd("select", "#colors", "Red", "Blue", "--by", "label")
        with self.assertRaisesRegex(ValueError, "(?i)option"):
            self.cmd("select", "#colors", "g", "absent")
        self.assertEqual(
            self.page("Array.from(colors.selectedOptions,o=>o.value)"), ["r", "b"]
        )

    def test_scroll_and_highlight(self):
        self.cmd("scroll", "down", "103")
        self.assertEqual(self.page("scrollY"), 103)
        self.cmd("scroll", "up", "103")
        self.cmd("scroll", "right", "72", "--selector", "#box")
        self.assertEqual(self.page("[scrollY, box.scrollLeft]"), [0, 72])
        self.cmd("scroll", "-s", "#box", "left", "22")
        self.assertEqual(self.page("box.scrollLeft"), 50)
        ref = self.ref("Bottom")
        self.cmd("scrollintoview", ref)
        self.assertTrue(
            self.page("last.getBoundingClientRect().bottom<=innerHeight && scrollY>0")
        )
        self.cmd("highlight", ref)
        self.assertTrue(self.page("getComputedStyle(last).outlineStyle==='solid'"))

    def mount_nested(self, kind):
        self.cmd(
            "eval",
            f"""(() => {{
          const host = document.createElement('{kind}');
          document.body.prepend(host);
          const root = host.contentDocument || host.attachShadow({{mode:'open'}});
          (root.body || root).innerHTML = `
            <input id=tick type=checkbox aria-label="Nested switch">
            <input id=field aria-label="Nested input">
            <select id=size aria-label="Nested choice"><option value=a>One</option><option value=b>Two</option></select>
            <div style="height:2000px"></div><button id=last>Nested bottom</button>`;
          window.fixture = {{host,root,tick:root.querySelector('#tick'),clicks:0}};
          fixture.tick.onclick = e => {{ if (e.isTrusted) fixture.clicks++; }};
          return true;
        }})()""",
        )

    def test_nested_check_keeps_target_identity(self):
        for kind in ("div", "iframe"):
            with self.subTest(kind=kind):
                self.mount_nested(kind)
                ref = self.ref("Nested switch")
                self.cmd("check", ref)
                self.cmd("check", ref)
                self.assertEqual(
                    self.page("[fixture.tick.checked,tick.checked,fixture.clicks]"),
                    [True, False, 1],
                )
                self.cmd("uncheck", ref)
                self.assertEqual(
                    self.page("[fixture.tick.checked,tick.checked,fixture.clicks]"),
                    [False, False, 2],
                )
                self.cmd(
                    "eval", "fixture.host.setAttribute('aria-disabled','true'),true"
                )
                with self.assertRaisesRegex(ValueError, "(?i)disabled"):
                    self.cmd("uncheck", ref)
                self.cmd("eval", "fixture.host.remove(),true")
                with self.assertRaisesRegex(ValueError, "(?i)stale"):
                    self.cmd("check", ref)
                self.assertFalse(self.page("tick.checked"))

    def test_nested_dom_actions_use_own_document(self):
        for kind in ("div", "iframe"):
            with self.subTest(kind=kind):
                self.mount_nested(kind)
                self.cmd("focus", self.ref("Nested input"))
                self.assertTrue(
                    self.page(
                        "fixture.root.activeElement===fixture.root.querySelector('#field')"
                    )
                )
                self.cmd("select", self.ref("Nested choice"), "Two", "--by", "label")
                self.assertTrue(
                    self.page(
                        "fixture.root.querySelector('#size').value==='b' && size.value==='s'"
                    )
                )
                bottom = self.ref("Nested bottom")
                self.cmd("scrollintoview", bottom)
                self.cmd("highlight", bottom)
                self.assertTrue(
                    self.page("""(() => {
                    const button=fixture.root.querySelector('#last');
                    return button.getBoundingClientRect().bottom<=button.ownerDocument.defaultView.innerHeight &&
                        button.style.outlineStyle==='solid' && !last.style.outlineStyle;
                })()""")
                )
                self.cmd("eval", "fixture.host.remove(),scrollTo(0,0),true")

    def test_upload_is_root_scoped(self):
        self.cmd("upload", "#file", "sample.txt")
        self.assertTrue(
            self.page("file.files[0].name==='sample.txt' && file.files[0].size===15")
        )
        self.assertIn(["change", "file", True, "", False], self.page("log"))
        for name in ("../sample.txt", "alias.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.cmd("upload", "#file", name)
        with self.assertRaisesRegex(ValueError, "(?i)denied"):
            self.cmd("open", "http://127.0.0.1:1/")
        self.assertEqual(self.cmd("get", "url"), self.url)


if __name__ == "__main__":
    unittest.main()
