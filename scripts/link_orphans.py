#!/usr/bin/env python3
"""Keep generated link lists so files and notes never sit orphaned in the graph.

Hubs and Bases list notes with queries, which draw no graph edges. For each
list entry this script writes a collapsed callout of plain wiki-links into its
owner note, between `<!-- orphan-links -->` markers, covering every file under
the entry's folders. Noise (node_modules, __pycache__, .orig files and the like)
and the owner itself are never listed.

The entries come from a JSON file (--lists) or from --list flags; nothing is
built in. Previews unless given --write. Safe to run repeatedly: an owner whose
block is already up to date is left alone, and only the text between the
markers is rewritten. With no markers yet, the block is appended under a
heading at the end of the owner note.

The vault root is --vault, else $VAULT_ROOT, else the nearest parent of the
current directory holding `.vault-skills.yaml` or `.obsidian/`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from check_vault import add_vault_arguments, apply_vault_arguments

START = "<!-- orphan-links -->"
END = "<!-- /orphan-links -->"
HEADING = "## Linked files"

SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".obsidian", ".smart-env", ".trash", ".claude"}
SKIP_SUFFIXES = (".orig", ".pyc", ".DS_Store", ".tmp")
UNSAFE = set("[]|#^")
ENTRY_KEYS = {"owner", "folders", "files", "title", "exts", "recurse", "also_recurse"}

# Each entry: the owner note that carries the list, the folders it covers, and
# whether to recurse. `exts` limits to those extensions (None = everything).
# See link_orphans.example.json for the format.
LISTS: list[dict] = []


def load_lists(path: Path) -> list[dict]:
    """Read and validate a JSON array of list entries."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("lists", [])
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON array of entries")
    entries = []
    for number, entry in enumerate(data, start=1):
        if not isinstance(entry, dict) or "owner" not in entry:
            raise ValueError(f"{path}: entry {number} needs an \"owner\"")
        unknown = set(entry) - ENTRY_KEYS
        if unknown:
            raise ValueError(f"{path}: entry {number} has unknown key(s): {', '.join(sorted(unknown))}")
        entry = dict(entry)
        entry.setdefault("title", "Files")
        if entry.get("exts") is not None:
            entry["exts"] = {ext.lower().lstrip(".") for ext in entry["exts"]}
        entries.append(entry)
    return entries


def parse_list_flag(value: str) -> dict:
    """Turn `OWNER=FOLDER[,FOLDER...]` into a list entry."""
    owner, sep, folders = value.partition("=")
    if not sep or not owner.strip() or not folders.strip():
        raise ValueError(f"--list expects OWNER=FOLDER[,FOLDER...], got {value!r}")
    return {
        "owner": owner.strip(),
        "folders": [folder.strip().strip("/") for folder in folders.split(",") if folder.strip()],
        "title": "Files",
    }


def walk(root: Path, folder: str, recurse: bool) -> list[str]:
    base = root / folder
    found: list[str] = []
    if not base.is_dir():
        return found
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        if not recurse and Path(current) != base:
            continue
        for name in sorted(files):
            if name.endswith(SKIP_SUFFIXES) or name.startswith("."):
                continue
            found.append((Path(current) / name).relative_to(root).as_posix())
    return found


def collect(root: Path, entry: dict) -> tuple[list[str], list[str]]:
    """Files to list for an entry, and files skipped for unsafe link characters."""
    exts = entry.get("exts")
    recursive = set(entry.get("also_recurse", []))
    default = entry.get("recurse", True)
    paths: list[str] = [f for f in entry.get("files", []) if (root / f).is_file()]
    for folder in entry.get("folders", []):
        paths += walk(root, folder, default or folder in recursive)
    owner = entry["owner"]
    # Obsidian doesn't resolve a link to a file with no extension (it draws an unresolved ghost node).
    paths = [p for p in paths if p != owner and "." in p.rsplit("/", 1)[-1]
             and (exts is None or p.rsplit(".", 1)[-1].lower() in exts)]
    unsafe = [p for p in paths if UNSAFE & set(p)]
    return sorted(set(paths) - set(unsafe)), unsafe


def link(path: str) -> str:
    if path.lower().endswith(".md"):
        return f"[[{path[:-3]}|{path.rsplit('/', 1)[-1][:-3]}]]"
    return f"[[{path}|{path.rsplit('/', 1)[-1]}]]"


def block(paths: list[str], title: str) -> str:
    lines = [START, f"> [!note]- {title} ({len(paths)})"]
    group = None
    for path in paths:
        parent = path.rsplit("/", 1)[0] if "/" in path else "(vault root)"
        if parent != group:
            group = parent
            lines += [">", f"> **{parent}**"]
        lines.append(f"> - {link(path)}")
    lines.append(END)
    return "\n".join(lines)


def merged(text: str, new_block: str, heading: str = HEADING) -> str:
    """Replace the text between the markers, or append the block under `heading`."""
    nl = "\r\n" if "\r\n" in text else "\n"
    new_block = new_block.replace("\n", nl)
    if text.startswith(START):
        start = 0
    else:
        start = text.find(nl + START)
        start = start + len(nl) if start >= 0 else -1
    if start >= 0:
        end = text.find(nl + END, start)
        if end >= 0:
            return text[:start] + new_block + text[end + len(nl) + len(END):]
    sep = "" if not text or text.endswith(nl) else nl
    lead = f"{nl}{heading}{nl}{nl}" if heading else nl
    return f"{text}{sep}{lead}{new_block}{nl}"


def sync(root: Path, write: bool, only: set[str] | None = None,
         lists: list[dict] | None = None, heading: str = HEADING) -> int:
    """Update every list (or just the owners in `only`); return how many changed."""
    changed = 0
    for entry in LISTS if lists is None else lists:
        owner = entry["owner"]
        if only is not None and owner not in only:
            continue
        path = root / owner
        if not path.is_file():
            print(f"Skip (owner missing): {owner}", file=sys.stderr)
            continue
        paths, unsafe = collect(root, entry)
        for item in unsafe:
            print(f"Skip (unsafe link characters): {item}", file=sys.stderr)
        if not paths:
            continue
        text = path.read_bytes().decode("utf-8")
        updated = merged(text, block(paths, entry.get("title", "Files")), heading)
        if updated == text:
            continue
        changed += 1
        print(f"{'Write' if write else 'Would write'}: {owner} ({len(paths)} links)")
        if write:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(updated.encode("utf-8"))
            os.replace(tmp, path)
    return changed


def add_list_arguments(parser: argparse.ArgumentParser) -> None:
    """Options shared with check_orphans.py for choosing the list entries."""
    parser.add_argument("--lists", type=Path, metavar="FILE",
                        help="JSON file of list entries (see link_orphans.example.json); also $LINK_ORPHANS_LISTS")
    parser.add_argument("--list", action="append", default=[], metavar="OWNER=FOLDER[,FOLDER]",
                        help="one list entry: owner note path and the folders it covers (repeatable)")
    parser.add_argument("--heading", default=HEADING,
                        help=f"heading added above a new block (default: {HEADING!r}; '' for none)")


def lists_from_arguments(args: argparse.Namespace) -> list[dict]:
    """Entries from --lists (or $LINK_ORPHANS_LISTS) plus --list; raises ValueError on bad input."""
    entries: list[dict] = []
    lists_file = args.lists or (Path(os.environ["LINK_ORPHANS_LISTS"]) if os.environ.get("LINK_ORPHANS_LISTS") else None)
    if lists_file:
        entries += load_lists(lists_file.expanduser())
    entries += [parse_list_flag(value) for value in args.list]
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_vault_arguments(parser)
    add_list_arguments(parser)
    parser.add_argument("--write", action="store_true", help="write the lists (default: preview)")
    parser.add_argument("--only", action="append", help="limit to this owner note (repeatable)")
    args = parser.parse_args()
    root = apply_vault_arguments(args)
    if not root.is_dir():
        print(f"error: vault folder not found: {root}", file=sys.stderr)
        return 2
    try:
        entries = lists_from_arguments(args)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not entries:
        print("error: no lists given; pass --lists FILE (or $LINK_ORPHANS_LISTS) or --list OWNER=FOLDER", file=sys.stderr)
        return 2
    changed = sync(root, args.write, set(args.only) if args.only else None, entries, args.heading)
    print(f"{changed} note(s) {'updated' if args.write else 'would change'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
