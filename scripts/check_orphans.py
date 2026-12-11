#!/usr/bin/env python3
"""Fail when a file is orphaned (nothing links to it) and not on the allow-list.

Read-only. By default it works the orphan list out itself (--source local): a
file is orphaned when no Markdown note other than itself links to or embeds it,
using check_vault.py's link resolution. Hidden files and folders are ignored,
as Obsidian ignores them. With --source obsidian it asks the running Obsidian
app instead, through the Obsidian CLI (`obsidian vault=<name> orphans`); when the
CLI isn't available it says so and skips that part.

Folders whose links are machine-local (--machine-local, default `Local/`) and
the paths in the --allow-list file (one path or `prefix/` per line, `#`
comments) are never reported. With --lists or --list (as in link_orphans.py),
it also previews link_orphans.py and fails if a generated list is out of date.

The vault root is --vault, else $VAULT_ROOT, else the nearest parent of the
current directory holding `.vault-skills.yaml` or `.obsidian/`.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import check_vault
import link_orphans
from check_vault import (
    WIKI_LINK,
    add_vault_arguments,
    apply_vault_arguments,
    file_index,
    link_target,
    vault_files,
    without_code,
)
from link_graph_report import resolve

# Markdown links and embeds, [text](path) and ![](path); URLs are ignored.
MARKDOWN_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
URL = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


def read_allow_list(path: Path | None) -> list[str]:
    if path is None:
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            entries.append(line)
    return entries


def allowed(path: str, entries: list[str], always: tuple[str, ...] | None = None) -> bool:
    always = check_vault.MACHINE_LOCAL_PREFIXES if always is None else always
    return any(path.startswith(e) if e.endswith("/") else path == e for e in (*always, *entries))


def resolve_file(source: str, target: str, paths: dict, names: dict) -> str | None:
    """Resolve like link_graph_report.resolve, but let a bare name prefer the note.

    `[[Tasks/Task Hub]]` opens `Task Hub.md` in Obsidian even when `Task Hub.base`
    sits next to it.
    """
    return resolve(source, target + ".md", paths, names) or resolve(source, target, paths, names)


def local_orphans(root: Path) -> list[str]:
    """Files no other note links to, resolved the way check_vault.py resolves links."""
    files = [
        path for path in vault_files(root)
        if not any(part.startswith(".") for part in path.relative_to(root).parts)
    ]
    paths, names = file_index(root, files)
    everything = {path.relative_to(root).as_posix() for path in files}
    linked: set[str] = set()
    for path in files:
        if path.suffix.lower() != ".md":
            continue
        source = path.relative_to(root).as_posix()
        try:
            content = without_code(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
        targets = [link_target(m.group(1)) for m in WIKI_LINK.finditer(content)]
        for m in MARKDOWN_LINK.finditer(content):
            raw = unquote(m.group(1)).split("#", 1)[0]
            if raw and not URL.match(raw):
                targets.append(link_target(raw))
        for target in targets:
            if not target or target.startswith(":"):
                continue
            hit = resolve_file(source, target, paths, names)
            if hit and hit != source:
                linked.add(hit)
    return sorted(everything - linked)


def obsidian_orphans(cli: str, vault_name: str) -> list[str] | None:
    """Ask the running Obsidian app; None when the CLI is missing or fails."""
    try:
        result = subprocess.run([cli, f"vault={vault_name}", "orphans"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        print("Orphan list skipped: the Obsidian CLI is unavailable (open Obsidian and try again).")
        return None
    if result.returncode != 0:
        print("Orphan list skipped: the Obsidian CLI returned an error.")
        return None
    return sorted(line.strip() for line in result.stdout.splitlines() if line.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_vault_arguments(parser)
    link_orphans.add_list_arguments(parser)
    parser.add_argument("--allow-list", type=Path, metavar="FILE",
                        help="file of paths or prefix/ entries that may stay orphaned; also $ORPHANS_ALLOW")
    parser.add_argument("--source", choices=("local", "obsidian"), default="local",
                        help="work the orphans out from the files (default) or ask the Obsidian CLI")
    parser.add_argument("--obsidian-cli", default="obsidian", metavar="CMD",
                        help="Obsidian CLI command for --source obsidian (default: obsidian)")
    parser.add_argument("--obsidian-vault", metavar="NAME",
                        help="vault name the Obsidian CLI knows (default: the vault folder's name)")
    parser.add_argument("--machine-local", action="append", metavar="PREFIX",
                        help="folder prefix that may hold orphans, e.g. Local/ (repeatable; default: Local/)")
    parser.add_argument("--limit", type=int, default=50, help="maximum orphans to print (default: 50)")
    args = parser.parse_args()

    root = apply_vault_arguments(args)
    if not root.is_dir():
        print(f"error: vault folder not found: {root}", file=sys.stderr)
        return 2
    if args.machine_local:
        check_vault.MACHINE_LOCAL_PREFIXES = tuple(args.machine_local)
    allow_file = args.allow_list or (Path(os.environ["ORPHANS_ALLOW"]) if os.environ.get("ORPHANS_ALLOW") else None)
    try:
        entries = read_allow_list(allow_file.expanduser() if allow_file else None)
        lists = link_orphans.lists_from_arguments(args)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    failures = 0
    if lists:
        stale = link_orphans.sync(root, False, lists=lists, heading=args.heading)
        if stale:
            print(f"{stale} generated link list(s) are out of date: run link_orphans.py --write with the same lists")
            failures += 1

    if args.source == "obsidian":
        found = obsidian_orphans(args.obsidian_cli, args.obsidian_vault or root.name)
        if found is None:
            return 1 if failures else 0
    else:
        found = local_orphans(root)

    orphans = [path for path in found if not allowed(path, entries)]
    for path in orphans[: args.limit]:
        print(f"ORPHAN: {path}")
    if len(orphans) > args.limit:
        print(f"... {len(orphans) - args.limit} more")
    where = ", ".join(check_vault.MACHINE_LOCAL_PREFIXES) or "(none)"
    print(f"{len(orphans)} orphaned file(s) outside {where} and the allow-list.")
    return 1 if failures or orphans else 0


if __name__ == "__main__":
    sys.exit(main())
