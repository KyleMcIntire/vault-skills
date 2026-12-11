import tempfile
import unittest
from pathlib import Path

import link_known_notes as known

PERSON = "---\ntags:\n  - person\naliases:\n  - {aliases}\n---\n"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


class LinkKnownNotesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def link(self, relative, allowed=None, skip=()):
        files = known.note_files(self.root, skip)
        candidates = known.candidates(self.root, files, False, allowed)
        return known.link_note(self.root, self.root / relative, candidates, 3)

    def test_several_links_on_one_line_do_not_nest(self):
        write(self.root, "People/Alex Example.md", PERSON.format(aliases="me"))
        write(self.root, "People/Sam Sample.md", PERSON.format(aliases="Sam"))
        write(self.root, "Notes/Day.md", "Sam called me about Sam Sample.\n")
        text, _ = self.link("Notes/Day.md")
        # Longer titles win, then links go in right to left without splicing.
        self.assertEqual(text, "Sam called [[People/Alex Example|me]] about [[People/Sam Sample|Sam Sample]].\n")

    def test_aliases_are_case_sensitive_and_skip_contractions(self):
        write(self.root, "People/Uncle Don.md", PERSON.format(aliases="Don"))
        write(self.root, "People/Pat Placeholder.md", PERSON.format(aliases="Manager"))
        write(self.root, "Notes/Day.md", "I don't know, my manager said.\nDon's visit.\n")
        _, replacements = self.link("Notes/Day.md")
        self.assertEqual(replacements, [])

    def test_titles_stay_case_insensitive(self):
        write(self.root, "Projects/Morning Brief.md", "---\ntype: project\n---\n")
        write(self.root, "Notes/Day.md", "Read the morning brief.\n")
        text, _ = self.link("Notes/Day.md")
        self.assertIn("[[Projects/Morning Brief|morning brief]]", text)

    def test_hidden_local_and_skipped_folders_are_not_edited(self):
        for folder in (".plugins/skills", ".claude", "Local", "Work/Meetings", "Templates"):
            write(self.root, f"{folder}/Note.md", "x\n")
        write(self.root, "Wiki/Note.md", "x\n")
        write(self.root, "Wiki/CLAUDE.md", "x\n")
        everything = {path.relative_to(self.root).as_posix() for path in known.note_files(self.root)}
        self.assertEqual(everything, {"Wiki/Note.md", "Work/Meetings/Note.md"})
        skipped = {path.relative_to(self.root).as_posix() for path in known.note_files(self.root, ["Work/"])}
        self.assertEqual(skipped, {"Wiki/Note.md"})

    def test_allow_list_limits_terms(self):
        write(self.root, "People/Sam Sample.md", PERSON.format(aliases="Sam"))
        write(self.root, "Places/Springfield, ST.md", "x\n")
        write(self.root, "Notes/Day.md", "Sam drove to Springfield, ST.\n")
        allow = self.root / "allow.txt"
        allow.write_text("# reviewed\nSpringfield, ST  # place\n", encoding="utf-8")
        text, _ = self.link("Notes/Day.md", allowed=known.read_allow_list(allow))
        self.assertEqual(text, "Sam drove to [[Places/Springfield, ST|Springfield, ST]].\n")

    def test_task_lines_of_any_status_are_skipped(self):
        write(self.root, "Places/Springfield, ST.md", "x\n")
        write(self.root, "Notes/Day.md", "- [-] Drive to Springfield, ST\n- [/] Springfield, ST trip\n")
        _, replacements = self.link("Notes/Day.md")
        self.assertEqual(replacements, [])

    def test_generated_regions_are_skipped(self):
        write(self.root, "Places/Springfield, ST.md", "x\n")
        write(self.root, "Notes/Day.md",
              "<!-- related-notes -->\nSpringfield, ST\n<!-- /related-notes -->\n"
              "<!-- claude-transcript sha256=" + "a" * 64 + " -->\nSpringfield, ST\n<!-- /claude-transcript -->\n"
              "Springfield, ST\n")
        _, replacements = self.link("Notes/Day.md")
        self.assertEqual([number for number, _, _ in replacements], [7])

    def test_line_endings_are_kept(self):
        write(self.root, "Places/Springfield, ST.md", "x\n")
        write(self.root, "Notes/Day.md", "One\r\nIn Springfield, ST today\r\n")
        text, _ = self.link("Notes/Day.md")
        self.assertEqual(text, "One\r\nIn [[Places/Springfield, ST|Springfield, ST]] today\r\n")

    def test_note_kinds(self):
        self.assertEqual(known.note_kind(Path("Places/Home.md"), {}), "place")
        self.assertEqual(known.note_kind(Path("X.md"), {"tags": ["#person"]}), "person")
        self.assertEqual(known.note_kind(Path("X.md"), {"type": ["project"]}), "project")
        self.assertEqual(known.note_kind(Path("X.md"), {}), "note")

    def test_places_folder_is_configurable(self):
        saved = known.PLACES_FOLDER
        known.PLACES_FOLDER = "Life/Places"
        try:
            self.assertEqual(known.note_kind(Path("Life/Places/Home.md"), {}), "place")
            self.assertEqual(known.note_kind(Path("Places/Home.md"), {}), "note")
        finally:
            known.PLACES_FOLDER = saved

    def test_example_allow_list_reads(self):
        terms = known.read_allow_list(Path(__file__).with_name("link_known_notes_allow.example.txt"))
        self.assertIn("Alex Example", terms)


if __name__ == "__main__":
    unittest.main()
