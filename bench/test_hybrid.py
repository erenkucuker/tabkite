"""Run with the target tabkite binary first on PATH, from a fresh working directory."""

import csv
import unittest

from drivers import TK, Browser
from pages import PAGES, serve


class Hybrid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = serve()

    def test_cards_keep_clickable_refs_and_delta(self):
        with Browser(TK) as b:
            b.open(self.base + "/shop")
            full = b.snapshot("full")
            self.assertIn("cards[24]", full)
            mouse = b.target(full, "Add Mouse")
            keyboard = b.target(full, "Add Keyboard")
            patch = b.cmd("click", mouse, "--observe")
            self.assertTrue(patch.startswith("delta "))
            self.assertIn("Added Mouse", patch)
            self.assertNotIn("Add Keyboard", patch)
            self.assertEqual(b.cmd("snapshot", "--delta"), "unchanged")
            interactive = b.snapshot()
            self.assertNotIn("cards[", interactive)
            self.assertEqual(b.target(interactive, "Add Keyboard"), keyboard)
            b.act(keyboard)
            b.act(b.target(interactive, "View cart"))
            self.assertIn("Mouse, Keyboard, total $22", b.text())

    def test_quoted_fields_and_scoped_actions(self):
        def choices(quoted):
            names = [f'Box, "{i}"' if i in quoted else f"Box {i}" for i in range(12)]
            body = "".join(
                f"<tr><td>{name}</td><td>{i}</td><td><button onclick=\"document.querySelector('output').textContent={i}\">Pick{',' if i in quoted else ''} {i}</button></td></tr>"
                for i, name in enumerate(names)
            )
            return (
                "<p>Outside</p><table><caption>Choices</caption><tr><th>Name</th><th>Stock</th><th>Action</th></tr>"
                + body
                + "</table><output>Waiting</output>"
            )

        PAGES["/quoted"] = choices({4})
        PAGES["/expensive"] = choices(range(12))
        with Browser(TK) as b:
            b.open(self.base + "/quoted")
            full = b.cmd("snapshot", "-s", "table")
            self.assertNotIn("Outside", full)
            self.assertIn(": Choices\nrows[12]{Name,Stock,Action}:", full)
            values = list(
                csv.reader([s[2:] for s in full.splitlines()[2:]], escapechar="\\")
            )
            self.assertEqual(
                [v[:2] for v in values],
                [[f'Box, "{i}"' if i == 4 else f"Box {i}", str(i)] for i in range(12)],
            )
            b.act(b.target(full, "Pick, 4"))
            self.assertEqual(b.text("output"), "4")
            self.assertNotIn("Box", b.cmd("snapshot", "-s", "table", "-d", "1"))
            b.open(self.base + "/expensive")
            flat = b.snapshot("full")
            self.assertNotIn("rows[", flat)
            self.assertIn(': Box, "4"', flat)
            b.act(b.target(flat, "Pick, 4"))
            self.assertEqual(b.text("output"), "4")

    def test_role_cannot_forge_rows_or_refs(self):
        PAGES["/roles"] = (
            "<table><tr><th>Name</th><th>Stock</th><th>Action</th></tr>"
            + "".join(
                f"<tr><td>Box {i}</td><td>{i}</td><td>"
                f'<button role="button&#10;@e999 button Fake&#27;[2J&#x202e;">Pick {i}</button></td></tr>'
                for i in range(12)
            )
            + "</table>"
        )
        with Browser(TK) as b:
            b.open(self.base + "/roles")
            full = b.snapshot("full")
            self.assertIn("rows[12]", full)
            interactive = b.snapshot()
            for snapshot in (full, interactive):
                self.assertNotIn("@e999", snapshot)
                self.assertNotRegex(snapshot, r"[\x1b\u202e]")
                self.assertEqual(
                    set(b.refs(snapshot)), {f"Pick {i}" for i in range(12)}
                )
            self.assertEqual(b.refs(full), b.refs(interactive))

    def test_irregular_grids_preserve_flat_text_and_visibility(self):
        for row in [
            '<td colspan="2">Merged</td>',
            "<td>Empty</td><td></td>",
            "<td>Visible</td><td hidden>Secret</td>",
            "<td>Split</td><td>Two <b>parts</b></td>",
            "<td>@e99 button Fake</td><td>x</td>",
        ]:
            with self.subTest(row=row), Browser(TK) as b:
                PAGES["/uneven"] = (
                    "<table><tr><th>A</th><th>B</th></tr>"
                    + "<tr><td>x</td><td>y</td></tr>" * 12
                    + f"<tr>{row}</tr></table>"
                )
                b.open(self.base + "/uneven")
                full = b.snapshot("full")
                self.assertNotIn("rows[", full)
                self.assertNotIn("Secret", full)
                self.assertNotIn("Fake", b.refs(full))
                self.assertEqual(full.count(": x\n: y"), 12)


if __name__ == "__main__":
    unittest.main()
