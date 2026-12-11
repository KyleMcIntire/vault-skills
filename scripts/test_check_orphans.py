import tempfile
import unittest
from pathlib import Path

import check_orphans as co


def write(root: Path, relative: str, text: str = "x\n") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class AllowedTests(unittest.TestCase):
    def test_exact_prefix_and_machine_local(self):
        entries = ["Makefile", "Scripts/__pycache__/"]
        always = ("Local/",)
        self.assertTrue(co.allowed("Makefile", entries, always))
        self.assertTrue(co.allowed("Scripts/__pycache__/x.pyc", entries, always))
        self.assertTrue(co.allowed("Local/anything/file.md", entries, always))
        self.assertFalse(co.allowed("Makefile.bak", entries, always))
        self.assertFalse(co.allowed("Wiki/Note.md", entries, always))

    def test_allow_list_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "allow.txt"
            path.write_text("# header\nREADME.md\nTemplates/   # used by Templater\n\n", encoding="utf-8")
            self.assertEqual(co.read_allow_list(path), ["README.md", "Templates/"])
        self.assertEqual(co.read_allow_list(None), [])

    def test_example_allow_list_reads(self):
        entries = co.read_allow_list(Path(__file__).with_name("orphans_allow.example.txt"))
        self.assertIn("Templates/", entries)


class LocalOrphanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_links_embeds_frontmatter_and_markdown_links_count(self):
        write(self.root, "Home.md", '---\nbanner: "![[Media/top.gif]]"\n---\n[[Wiki/Alpha]] ![[pic.png]] [doc](Files/My%20Doc.pdf)\n')
        write(self.root, "Wiki/Alpha.md", "[[Home]]\n")
        write(self.root, "Media/top.gif")
        write(self.root, "pic.png")
        write(self.root, "Files/My Doc.pdf")
        self.assertEqual(co.local_orphans(self.root), [])

    def test_self_links_code_urls_and_hidden_files(self):
        write(self.root, "A.md", "[[A]] `[[B]]`\n```\n[[C]]\n```\n[site](https://example.invalid/B.md)\n")
        write(self.root, "B.md")
        write(self.root, "C.md")
        write(self.root, ".hidden/D.md")
        write(self.root, ".vault-skills.yaml")
        self.assertEqual(co.local_orphans(self.root), ["A.md", "B.md", "C.md"])

    def test_bare_name_prefers_the_note_over_a_base(self):
        write(self.root, "Home.md", "[[Tasks/Task Hub]]\n")
        write(self.root, "Tasks/Task Hub.md", "[[Home]] ![[Tasks/Task Hub.base]]\n")
        write(self.root, "Tasks/Task Hub.base", "views: []\n")
        self.assertEqual(co.local_orphans(self.root), [])


if __name__ == "__main__":
    unittest.main()
