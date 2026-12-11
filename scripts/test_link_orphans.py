import json
import tempfile
import unittest
from pathlib import Path

import link_orphans as lo


class LinkOrphansTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for rel in ["Owner.md", "Files/a.pdf", "Files/sub/b.md", "Files/node_modules/x.md",
                    "Files/__pycache__/c.pyc", "Files/old.orig", "Files/bad#name.md", "Files/.hidden.md",
                    "Files/README"]:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        (self.root / "Owner.md").write_text("# Owner\n", encoding="utf-8")
        self.entry = {"owner": "Owner.md", "folders": ["Files"], "title": "Files"}

    def test_collect_skips_noise_hidden_extensionless_and_unsafe_names(self):
        paths, unsafe = lo.collect(self.root, self.entry)
        self.assertEqual(paths, ["Files/a.pdf", "Files/sub/b.md"])
        self.assertEqual(unsafe, ["Files/bad#name.md"])

    def test_extension_filter_and_no_recurse(self):
        paths, _ = lo.collect(self.root, {**self.entry, "exts": {"md"}})
        self.assertEqual(paths, ["Files/sub/b.md"])
        paths, _ = lo.collect(self.root, {**self.entry, "recurse": False})
        self.assertEqual(paths, ["Files/a.pdf"])

    def test_links_use_path_and_label(self):
        self.assertEqual(lo.link("Files/sub/b.md"), "[[Files/sub/b|b]]")
        self.assertEqual(lo.link("Files/a.pdf"), "[[Files/a.pdf|a.pdf]]")

    def test_merge_appends_then_replaces_only_between_markers(self):
        first = lo.merged("# Owner\nkeep\n", lo.block(["Files/a.pdf"], "Files"))
        self.assertIn(lo.HEADING, first)
        second = lo.merged(first + "after\n", lo.block(["Files/a.pdf", "Files/sub/b.md"], "Files"))
        self.assertIn("b|b", second)
        self.assertTrue(second.startswith("# Owner\nkeep\n"))
        self.assertTrue(second.endswith("after\n"))
        self.assertEqual(second.count(lo.HEADING), 1)

    def test_merge_keeps_crlf_and_custom_heading(self):
        text = lo.merged("# Owner\r\n", lo.block(["Files/a.pdf"], "Files"), "## Files")
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertIn("## Files\r\n", text)
        self.assertNotIn("\n", lo.merged(text, lo.block(["Files/sub/b.md"], "Files")).replace("\r\n", ""))

    def test_sync_is_idempotent_and_previews_by_default(self):
        self.assertEqual(lo.sync(self.root, False, lists=[self.entry]), 1)
        self.assertNotIn(lo.START, (self.root / "Owner.md").read_text(encoding="utf-8"))
        self.assertEqual(lo.sync(self.root, True, lists=[self.entry]), 1)
        self.assertEqual(lo.sync(self.root, True, lists=[self.entry]), 0)

    def test_sync_skips_missing_owner(self):
        self.assertEqual(lo.sync(self.root, True, lists=[{**self.entry, "owner": "Nope.md"}]), 0)

    def test_load_lists_and_list_flag(self):
        path = self.root / "lists.json"
        path.write_text(json.dumps({"lists": [{"owner": "Owner.md", "folders": ["Files"], "exts": [".MD"]}]}), encoding="utf-8")
        entries = lo.load_lists(path)
        self.assertEqual(entries[0]["exts"], {"md"})
        self.assertEqual(entries[0]["title"], "Files")
        path.write_text(json.dumps([{"owner": "Owner.md", "folder": ["Files"]}]), encoding="utf-8")
        with self.assertRaises(ValueError):
            lo.load_lists(path)
        self.assertEqual(lo.parse_list_flag("Hub.md=Wiki, Notes/")["folders"], ["Wiki", "Notes"])
        with self.assertRaises(ValueError):
            lo.parse_list_flag("Hub.md")

    def test_example_lists_load(self):
        entries = lo.load_lists(Path(__file__).with_name("link_orphans.example.json"))
        self.assertTrue(all(entry["owner"].endswith(".md") for entry in entries))


if __name__ == "__main__":
    unittest.main()
