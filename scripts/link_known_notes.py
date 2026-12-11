#!/usr/bin/env python3
"""Add conservative inline wiki-links for unambiguous existing note titles.

Person notes (tagged `person`, or --person-tag) are also matched by their
frontmatter aliases, so a short name such as "Alex" can link to the full person
note. Aliases match case-sensitively, so an alias never links an ordinary
lowercase word.

With --allow-list FILE (or $LINK_KNOWN_NOTES_ALLOW), only the terms it lists are
linked. --suggest prints draft entries for people, places, and projects to
review into that file.

Hidden folders, Local/, Media/, Templates/, CLAUDE.md and AGENTS.md are never
edited, and neither are the folders named with --skip (repeatable). Lines with
links, code, headings or tasks, and generated regions between marker comments
(see --protect-marker), are left alone.

Runs as a dry run by default. Pass --write to modify notes after reviewing the
reported file set.

The vault root is --vault, else $VAULT_ROOT, else the nearest parent of the
current directory holding `.vault-skills.yaml` or `.obsidian/`.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import check_vault
from check_vault import add_vault_arguments, apply_vault_arguments


# Never edited, at any depth; check_vault's set and --exclude are added at run time.
EXCLUDED_DIRECTORIES = {
    "Local",
    "Media",
    "Templates",
    "node_modules",
}
# Folder whose notes count as places for --suggest. Set with --places-folder.
PLACES_FOLDER = "Places"
PERSON_TAG = "person"
SUGGESTED_KINDS = ("person", "place", "project")
CODE_FENCE = re.compile(r"^\s*([`~]{3,})")
# Any status counts: [ ], [x], [/], [-], and custom ones.
TASK_LINE = re.compile(r"^\s*[-*+]\s+\[.\]\s+")
HEADING = re.compile(r"^\s*#{1,6}\s+")
PROTECTED_MARKUP = re.compile(r"\[\[|\]\]|`|\[.*?\]\([^)]*\)|!\[")
WORD = re.compile(r"[\w-]+", re.UNICODE)
FRONTMATTER_KEY = re.compile(r"^([\w -]+):\s*(.*)$")
# Importers and generators own the text between `<!-- name ... -->` and
# `<!-- /name -->`; some hash it and stop updating a note whose region changed,
# so those regions are never linked. A marker matches when its name starts with
# one of these prefixes. Add more with --protect-marker.
PROTECTED_MARKERS = ["claude-", "codex-", "related-notes", "orphan-links"]


def generated_start(markers: list[str] | None = None) -> re.Pattern[str]:
    names = "|".join(re.escape(name) for name in (markers or PROTECTED_MARKERS))
    return re.compile(rf"<!-- ((?:{names})[\w-]*)(?: [^>]*)? -->")


GENERATED_START = generated_start()
EXISTING_LINK = re.compile(r"\[\[([^\]|#\\]+)")


@dataclass(frozen=True)
class Candidate:
    title: str
    target: str
    pattern: re.Pattern[str]
    kind: str = "note"


def note_files(root: Path, skip: list[str] | tuple[str, ...] = ()) -> list[Path]:
    """Markdown notes that may be edited; `skip` holds vault-relative folders to leave out."""
    excluded = EXCLUDED_DIRECTORIES | check_vault.EXCLUDED_DIRECTORIES
    prefixes = tuple(folder.strip("/") + "/" for folder in skip if folder.strip("/"))
    prefixes += tuple(check_vault.MACHINE_LOCAL_PREFIXES)
    files: list[Path] = []
    for path in root.rglob("*.md"):
        relative = path.relative_to(root)
        if any(part in excluded or part.startswith(".") for part in relative.parts):
            continue
        if relative.as_posix().startswith(prefixes):
            continue
        if path.name in ("AGENTS.md", "CLAUDE.md"):
            continue
        files.append(path)
    return sorted(files)


def words(value: str) -> list[str]:
    return WORD.findall(value)


def link_pattern(title: str, case_sensitive: bool = False) -> re.Pattern[str]:
    """Match a title only when it is not embedded in a larger word, path, or email."""
    # An apostrophe after the term means a contraction or possessive ("don't").
    return re.compile(
        rf"(?<![\w@/.-]){re.escape(title)}(?![\w@/'’-]|\.\w)",
        0 if case_sensitive else re.IGNORECASE,
    )


def note_kind(relative: Path, metadata: dict[str, list[str]]) -> str:
    if PERSON_TAG in {tag.lstrip("#") for tag in metadata.get("tags", [])}:
        return "person"
    places = tuple(Path(PLACES_FOLDER.strip("/")).parts)
    if places and relative.parts[: len(places)] == places:
        return "place"
    if metadata.get("type") == ["project"]:
        return "project"
    return "note"


def read_allow_list(path: Path) -> set[str]:
    """Return the listed terms; text after `#` on a line is a comment."""
    terms = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        term = line.split("#", 1)[0].strip()
        if term:
            terms.add(term)
    return terms


def frontmatter_lists(path: Path) -> dict[str, list[str]]:
    """Read simple list-valued frontmatter keys such as tags and aliases."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return {}
    if not lines or lines[0] != "---":
        return {}
    values: dict[str, list[str]] = {}
    key: str | None = None
    for line in lines[1:]:
        if line in {"---", "..."}:
            break
        item = line.strip()
        if key and item.startswith("- "):
            values[key].append(item[2:].strip().strip("\"'"))
            continue
        match = FRONTMATTER_KEY.match(line)
        if not match:
            key = None
            continue
        key, value = match.group(1).strip(), match.group(2).strip()
        values[key] = []
        if value.startswith("[") and value.endswith("]"):
            values[key] = [part.strip().strip("\"'") for part in value[1:-1].split(",")]
        elif value:
            values[key] = [value.strip("\"'")]
    return {name: [value for value in items if value] for name, items in values.items()}


def candidates(
    root: Path, files: list[Path], include_single_words: bool, allowed: set[str] | None = None
) -> list[Candidate]:
    """Return only note titles and person aliases that uniquely identify one vault note.

    With `allowed`, keep only the candidates whose term is listed.
    """
    grouped: dict[str, set[Path]] = defaultdict(set)
    labels: dict[str, str] = {}
    aliases: set[str] = set()
    kinds: dict[Path, str] = {}
    for path in files:
        title = path.stem.strip()
        title_words = words(title)
        if len(title_words) >= 2 or (
            include_single_words and len(title_words) == 1 and len(title_words[0]) >= 6
        ):
            grouped[title.casefold()].add(path)
            labels.setdefault(title.casefold(), title)

    # Aliases on person notes are explicit names, so short ones are allowed.
    for path in files:
        metadata = frontmatter_lists(path)
        kinds[path] = note_kind(path.relative_to(root), metadata)
        if kinds[path] != "person":
            continue
        for alias in metadata.get("aliases", []):
            if len(alias) >= 2:
                grouped[alias.casefold()].add(path)
                labels.setdefault(alias.casefold(), alias)
                if alias.casefold() != path.stem.strip().casefold():
                    aliases.add(alias.casefold())

    result: list[Candidate] = []
    for key, grouped_paths in grouped.items():
        if len(grouped_paths) != 1 or (allowed is not None and labels[key] not in allowed):
            continue
        path = next(iter(grouped_paths))
        target = path.relative_to(root).with_suffix("").as_posix()
        pattern = link_pattern(labels[key], case_sensitive=key in aliases)
        result.append(Candidate(labels[key], target, pattern, kinds[path]))
    return sorted(result, key=lambda item: (-len(item.title), item.title.casefold()))


def generated_lines(lines: list[str]) -> set[int]:
    """Return 1-based line numbers inside session-sync generated regions."""
    protected: set[int] = set()
    number = 0
    while number < len(lines):
        start = GENERATED_START.search(lines[number])
        if not start:
            number += 1
            continue
        # Transcripts can quote their own end marker, so the last one closes it.
        closing = f"<!-- /{start.group(1)} -->"
        stop = max(
            (index for index in range(number, len(lines)) if closing in lines[index]),
            default=len(lines) - 1,
        )
        protected.update(range(number + 1, stop + 2))
        number = stop + 1
    return protected


def is_editable_line(line: str, in_fence: bool) -> bool:
    if in_fence or not line.strip():
        return False
    if line.endswith("  "):
        return False
    if HEADING.match(line) or TASK_LINE.match(line):
        return False
    return not PROTECTED_MARKUP.search(line)


def link_note(
    root: Path,
    path: Path,
    candidates: list[Candidate],
    max_links: int,
) -> tuple[str, list[tuple[int, str, str]]]:
    """Return proposed content and each replacement without writing the note."""
    source = path.relative_to(root).with_suffix("").as_posix()
    lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    frontmatter = bool(lines and lines[0].rstrip("\r\n") == "---")
    generated = generated_lines(lines)
    in_fence: tuple[str, int] | None = None
    # Skip targets the note already links to, so repeated runs add nothing.
    existing = {match.group(1).strip().casefold() for match in EXISTING_LINK.finditer("".join(lines))}
    linked_targets = {
        candidate.target
        for candidate in candidates
        if candidate.target.casefold() in existing
        or Path(candidate.target).name.casefold() in existing
    }
    replacements: list[tuple[int, str, str]] = []

    for number, original in enumerate(lines, start=1):
        line = original.rstrip("\r\n")
        ending = original[len(line) :]
        if frontmatter:
            if number > 1 and line in {"---", "..."}:
                frontmatter = False
            continue

        fence = CODE_FENCE.match(line)
        if fence:
            marker = fence.group(1)
            if in_fence is None:
                in_fence = (marker[0], len(marker))
            elif marker[0] == in_fence[0] and len(marker) >= in_fence[1]:
                in_fence = None
            continue

        if number in generated or not is_editable_line(line, in_fence is not None):
            continue

        selected: list[tuple[re.Match[str], Candidate]] = []
        for candidate in candidates:
            if len(selected) >= max_links:
                break
            if candidate.target == source or candidate.target in linked_targets:
                continue
            matched = False
            for match in candidate.pattern.finditer(line):
                overlaps = any(
                    match.start() < chosen.end() and match.end() > chosen.start()
                    for chosen, _ in selected
                )
                if overlaps:
                    continue
                selected.append((match, candidate))
                matched = True
                break
            if matched:
                linked_targets.add(candidate.target)

        updated = line
        # Replace right to left so earlier offsets stay valid.
        for match, candidate in sorted(selected, key=lambda item: item[0].start(), reverse=True):
            visible = match.group(0)
            replacement = f"[[{candidate.target}|{visible}]]"
            updated = updated[: match.start()] + replacement + updated[match.end() :]
        if updated != line:
            lines[number - 1] = updated + ending
            replacements.append((number, line, updated))

    return "".join(lines), replacements


def main() -> int:
    global PLACES_FOLDER, PERSON_TAG, GENERATED_START
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_vault_arguments(parser)
    parser.add_argument(
        "--write",
        action="store_true",
        help="apply the proposed links (default: report only)",
    )
    parser.add_argument(
        "--include-single-words",
        action="store_true",
        help="also consider unique single-word titles with at least six characters",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="NOTE",
        help="only add links to this note title or vault path (repeatable)",
    )
    parser.add_argument(
        "--max-links-per-note",
        type=int,
        default=3,
        help="maximum links added to one note (default: 3)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=30,
        help="maximum changed notes to list (default: 30)",
    )
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="FOLDER",
        help="vault-relative folder whose notes are never edited (repeatable)",
    )
    parser.add_argument(
        "--allow-list",
        type=Path,
        metavar="FILE",
        help="only link the terms listed in this file (default: $LINK_KNOWN_NOTES_ALLOW, else every unambiguous title)",
    )
    parser.add_argument(
        "--places-folder",
        default=PLACES_FOLDER,
        metavar="FOLDER",
        help=f"folder whose notes --suggest treats as places (default: {PLACES_FOLDER})",
    )
    parser.add_argument(
        "--person-tag",
        default=PERSON_TAG,
        metavar="TAG",
        help=f"tag that marks person notes, whose aliases also link (default: {PERSON_TAG})",
    )
    parser.add_argument(
        "--protect-marker",
        action="append",
        default=[],
        metavar="NAME",
        help="also leave alone text between <!-- NAME... --> and <!-- /NAME... --> (repeatable)",
    )
    parser.add_argument(
        "--suggest",
        action="store_true",
        help="ignore the allow-list and print draft entries for people, places, and projects",
    )
    args = parser.parse_args()
    if args.max_links_per_note < 1:
        parser.error("--max-links-per-note must be at least 1")

    root = apply_vault_arguments(args)
    if not root.is_dir():
        print(f"error: vault folder not found: {root}", file=sys.stderr)
        return 2
    PLACES_FOLDER = args.places_folder
    PERSON_TAG = args.person_tag.lstrip("#")
    GENERATED_START = generated_start(PROTECTED_MARKERS + args.protect_marker)
    allow_file = args.allow_list or (
        Path(os.environ["LINK_KNOWN_NOTES_ALLOW"]) if os.environ.get("LINK_KNOWN_NOTES_ALLOW") else None
    )
    if allow_file is not None:
        allow_file = allow_file.expanduser()
        if not allow_file.is_file():
            print(f"error: allow-list not found: {allow_file}", file=sys.stderr)
            return 2
    files = note_files(root, args.skip)
    allowed = None
    if not args.suggest and allow_file is not None:
        allowed = read_allow_list(allow_file)
    known = candidates(root, files, args.include_single_words, allowed)
    if args.suggest:
        print_suggestions(root, files, [item for item in known if item.kind in SUGGESTED_KINDS])
        return 0
    if args.target:
        wanted = {name.removesuffix(".md").casefold() for name in args.target}
        known = [
            item
            for item in known
            if item.target.casefold() in wanted or Path(item.target).name.casefold() in wanted
        ]
        if not known:
            parser.error("no unambiguous link candidates match --target")
    changes: list[tuple[Path, str, list[tuple[int, str, str]]]] = []

    for path in files:
        try:
            updated, replacements = link_note(root, path, known, args.max_links_per_note)
        except UnicodeDecodeError:
            continue
        if replacements:
            changes.append((path, updated, replacements))

    action = "Will update" if args.write else "Would update"
    total_links = sum(len(replacements) for _, _, replacements in changes)
    source = f"allow-listed in {allow_file.name}" if allowed is not None else "unambiguous"
    print(
        f"Indexed {len(known)} {source} note titles across {len(files)} notes. "
        f"{action} {len(changes)} notes with {total_links} new wiki-link(s)."
    )
    for path, _, replacements in changes[: args.limit]:
        relative = path.relative_to(root).as_posix()
        lines = ", ".join(str(number) for number, _, _ in replacements)
        print(f"{relative}: {len(replacements)} link(s) on line(s) {lines}")
    if len(changes) > args.limit:
        print(f"... {len(changes) - args.limit} more notes not shown")

    if not args.write:
        print("Dry run only. Review the file list, then rerun with --write to apply it.")
        return 0

    for path, updated, _ in changes:
        path.write_bytes(updated.encode("utf-8"))
    print("Applied proposed wiki-links.")
    return 0


def print_suggestions(root: Path, files: list[Path], known: list[Candidate]) -> None:
    """Print allow-list lines for the candidates that would add links, busiest first."""
    hits: dict[str, list[str]] = defaultdict(list)
    by_title = {item.title: item for item in known}
    for path in files:
        try:
            _, replacements = link_note(root, path, known, len(known) or 1)
        except UnicodeDecodeError:
            continue
        relative = path.relative_to(root).as_posix()
        for number, old, new in replacements:
            for title in re.findall(r"\[\[[^|\]]+\|([^\]]+)\]\]", new):
                item = next((value for key, value in by_title.items() if key.casefold() == title.casefold()), None)
                if item and f"|{title}]]" not in old:
                    hits[item.title].append(f"{relative}:{number}")
    print("# Draft allow-list: keep the terms that should link, delete or comment out the rest.")
    for title in sorted(hits, key=lambda key: (-len(hits[key]), key.casefold())):
        item = by_title[title]
        print(f"{title}  # {item.kind} -> {item.target}; {len(hits[title])} link(s), e.g. {hits[title][0]}")


if __name__ == "__main__":
    raise SystemExit(main())
