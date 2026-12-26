"""Run with the target tabkite binary first on PATH, from a fresh working directory."""

import unittest
from contextlib import closing

from drivers import TK, Browser
from pages import PAGES, serve
from run import nested

TREES = """<output>Waiting</output>
<button onclick="frame.remove()">Detach</button>
<button onclick="cover.hidden=false">Cover</button>
<main tabindex=0><div id=host>
  <button slot=action onclick="if(event.isTrusted)document.querySelector('output').textContent='Assigned'">Slotted</button>
  <span slot=name>Projected name</span><span>Unassigned</span>
</div></main>
<script>
const shadow = host.attachShadow({mode:'open'});
shadow.innerHTML = `<slot name=action>Unused fallback</slot><slot name=empty>Fallback text</slot>
<button><slot name=name></slot></button><div id=inner></div>`;
const sub = shadow.querySelector('#inner').attachShadow({mode:'open'});
sub.innerHTML = `<div style="position:relative"><iframe src=/tree-child style="display:block;width:650px;height:250px;border:6px solid"></iframe>
<div hidden style="position:absolute;inset:0;background:white"></div></div>`;
const frame = sub.querySelector('iframe'), cover = sub.querySelector('div[hidden]');
</script>"""
CHILD = """<div id=fieldhost></div><script>
const fields = fieldhost.attachShadow({mode:'open'});
fields.innerHTML = `<section id=editor><p>Child text</p><span id=label>Detail name</span>
<input aria-label=old aria-labelledby=label><select aria-label=Variant><option value=red>Rose<option value=blue>Sky</select>
<button>Commit</button><button disabled>Locked</button></section>`;
const input=fields.querySelector('input'), select=fields.querySelector('select');
fields.querySelector('button').onclick=e=>{
  if (e.isTrusted) top.document.querySelector('output').textContent =
    [input.value,select.value,input.getAttribute('aria-label'),input.getAttribute('aria-labelledby')].join(':');
};
</script>"""


class Trees(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = serve()
        other = serve()
        PAGES["/trees"] = TREES
        PAGES["/tree-child"] = CHILD
        PAGES["/opaque"] = f"""<div id=host></div><iframe src="{other}/child"></iframe>
        <iframe sandbox srcdoc="<button>Sandboxed</button>"></iframe>
        <script>host.attachShadow({{mode:'closed'}}).innerHTML='<button>Closed</button>'</script>"""

    def test_trusted_benchmark_actions(self):
        with closing(Browser(TK)) as b:
            for kind in ("shadow", "frame"):
                with self.subTest(kind=kind):
                    nested(b, self.base, kind)

    def test_composed_scopes_labels_and_stable_form_refs(self):
        with closing(Browser(TK)) as b:
            b.open(self.base + "/trees")
            full = b.snapshot("full")
            self.assertEqual(full.count("Slotted"), 1)
            self.assertIn("Fallback text", full)
            self.assertNotIn("Unused fallback", full)
            self.assertNotIn("Unassigned", full)
            self.assertIn("button Projected name", full)
            self.assertIn("Child text", full)
            actions = b.snapshot()
            self.assertNotIn("Child text", actions)
            self.assertEqual(b.target(full, "Commit"), b.target(actions, "Commit"))
            b.act(b.target(actions, "Slotted"))
            self.assertEqual(b.text("output"), "Assigned")
            self.assertNotIn("Commit", b.cmd("snapshot", "-s", "#host", "-d", "1"))
            scoped = b.cmd("snapshot", "-i", "-s", "#editor")
            self.assertNotIn("Slotted", scoped)
            self.assertEqual(b.cmd("snapshot", "--delta"), "unchanged")
            commit = b.target(scoped, "Commit")
            self.assertEqual(commit, b.target(full, "Commit"))
            b.act(b.target(scoped, "Detail name"), "Ada")
            b.cmd("select", b.target(scoped, "Variant *red:Rose|blue:Sky"), "blue")
            b.act(commit)
            self.assertEqual(b.text("output"), "Ada:blue:old:label")

    def test_outer_cover_disabled_and_detached_frame(self):
        with closing(Browser(TK)) as b:
            b.open(self.base + "/trees")
            actions = b.snapshot()
            with self.assertRaisesRegex(ValueError, "Disabled"):
                b.act(b.target(actions, "Locked [disabled]"))
            b.act(b.target(actions, "Cover"))
            with self.assertRaisesRegex(ValueError, "obscured"):
                b.act(b.target(actions, "Commit"))
            b.act(b.target(actions, "Detach"))
            with self.assertRaisesRegex(ValueError, "Stale"):
                b.act(b.target(actions, "Detail name"), "No")
            self.assertEqual(b.text("output"), "Waiting")

    def test_replacement_during_locator_resolution(self):
        PAGES["/replace-tree"] = """<output>Waiting</output><div id=host></div><script>
        const root=host.attachShadow({mode:'open'});
        root.innerHTML=`<button onclick="document.querySelector('output').textContent='Wrong'">Original</button>`;
        const b=root.firstChild;
        new MutationObserver(()=>b.replaceWith(b.cloneNode(true))).observe(b,{attributes:true});
        </script>"""
        with closing(Browser(TK)) as b:
            b.open(self.base + "/replace-tree")
            old = b.target(b.snapshot(), "Original")
            with self.assertRaisesRegex(ValueError, "Stale"):
                b.act(old)
            self.assertEqual(b.text("output"), "Waiting")
            self.assertNotEqual(b.target(b.snapshot(), "Original"), old)

    def test_opaque_trees_excluded_even_when_scoped(self):
        with closing(Browser(TK)) as b:
            b.open(self.base + "/opaque")
            self.assertEqual(b.snapshot("full"), "(empty)")
            with self.assertRaisesRegex(ValueError, "No matching content"):
                b.cmd("snapshot", "-s", "button")


if __name__ == "__main__":
    unittest.main()
