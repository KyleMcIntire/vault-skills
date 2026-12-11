#!/usr/bin/env python3
"""Copy local Claude Code sessions into an Obsidian vault as notes. Preview unless --write is set.

Each session becomes one note under the sessions folder (default Media/Chats/),
with each subagent in Background/. The transcript sits between generated
markers; text you add outside them survives every refresh, and a transcript
edited by hand is left alone (its checksum ignores link targets, so links that
Obsidian rewrites after a move don't count as edits). A hub note gets a sync
status line and all-time tool usage totals, kept in .claude-tool-stats.json so
they outlast Claude Code's own log cleanup.

Names of people with notes (tagged `person`) link to those notes. Jira ticket
IDs link only when --jira-keys is given. Standard library only.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_vault import find_vault_root  # noqa: E402
import session_markdown  # noqa: E402
from session_markdown import (  # noqa: E402
    activity_iso, atomic_write, chain_linkers, code_span, compact, digest, emojify, icon_pattern, inline, link_label,
    local_time, lock_path, markdown_inline, parse_activity_time, people_index, people_linker, plain_newlines, plural,
    redact, set_timezone, ticket_index, ticket_linker, ticket_references, tool_counts_summary, transcript, try_lock,
)

FOLDER = Path("Media") / "Chats"
HUB_NAME = "Claude Session Hub.md"
HUB = FOLDER / HUB_NAME
DEFAULT_USER_ICON = ":TwBustInSilhouette:"
BEGIN = re.compile(r"<!-- claude-transcript sha256=([a-f0-9]{64}) -->\n")
END = "<!-- /claude-transcript -->"
SYNC_BEGIN = "<!-- claude-sync-status -->"
SYNC_END = "<!-- /claude-sync-status -->"
TOKEN_FIELDS = {
    "total": "claude tokens total",
    "input_tokens": "claude tokens input",
    "cache_creation_input_tokens": "claude tokens cache write",
    "cache_read_input_tokens": "claude tokens cache read",
    "output_tokens": "claude tokens output",
}
SOURCES = {"cli": "Claude Code CLI", "sdk-ts": "Agent SDK (TypeScript)", "sdk-py": "Agent SDK (Python)",
           "local-agent": "Claude app (agent mode)"}
# The Claude desktop app keeps agent-mode sessions here, in Claude Code's transcript format.
if sys.platform == "win32":
    APP_SESSIONS = Path(os.environ.get("APPDATA", Path.home())) / "Claude" / "local-agent-mode-sessions"
elif sys.platform == "darwin":
    APP_SESSIONS = Path.home() / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
else:
    APP_SESSIONS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Claude" / "local-agent-mode-sessions"
RUNS_NAME = "Claude Scheduled Runs.md"
RUNS_BEGIN = "<!-- claude-scheduled-runs -->"
RUNS_END = "<!-- /claude-scheduled-runs -->"
STATS_BEGIN = "<!-- claude-tool-stats -->"
STATS_END = "<!-- /claude-tool-stats -->"
# Per-session tool counts, so the hub's totals survive Claude Code deleting old
# transcripts. A dotfile, so Obsidian and its Sync skip it; it is rebuilt from
# the notes when missing.
STATS_NAME = ".claude-tool-stats.json"
# A tool call's callout header in a note, and a loaded skill's (either icon style).
NOTE_TOOL = re.compile(rf"(?:> ){{2,}}\[!(example|warning|failure)\]- {icon_pattern('TwWrench')} (.+?)(?: · |$)")
NOTE_SKILL = re.compile(rf"(?:> )+\[!note\] {icon_pattern('TwBlueBook')} Skill loaded · (.+?)(?: · |$)")
QUOTE = re.compile(r"^(?:> ?)+")
# Obsidian rewrites wiki-link targets inside transcripts when a linked note
# moves. The checksum ignores targets, so such moves don't freeze a note.
LINK_TARGET = re.compile(r"\[\[[^\[\]|]*(?=[|\]])")
# Icon style for everything the importer writes. The code builds Iconize Twemoji
# shortcodes; the command line writes Unicode emoji unless --iconize is given.
def plain_icons(text: str) -> str:
    return text


STYLE = plain_icons


def transcript_digest(body: str) -> str:
    return digest(LINK_TARGET.sub("[[", body))


class EditedTranscriptError(ValueError):
    """A generated transcript was edited and must remain untouched."""


def project_path(name: str) -> Path | None:
    """Recover a project's path from its folder name by walking matching directories."""
    def walk(base: Path, rest: str) -> Path | None:
        if not rest:
            return base
        try:
            children = sorted((child for child in base.iterdir() if child.is_dir()), key=lambda child: -len(child.name))
        except OSError:
            return None
        for child in children:
            encoded = re.sub(r"[^A-Za-z0-9]", "-", child.name)
            if rest == encoded or rest.startswith(encoded + "-"):
                found = walk(child, rest[len(encoded) + 1:])
                if found:
                    return found
        return None
    if name.startswith("-"):
        return walk(Path("/"), name[1:])
    # Windows: a drive path such as "D:\Code\app" is encoded as "D--Code-app".
    drive = re.match(r"([A-Za-z])--", name)
    return walk(Path(f"{drive.group(1)}:/"), name[3:]) if drive else None


def project_label(name: str) -> str:
    """Show a project as its path under the home folder, such as Repos/website."""
    return home_label(project_path(name)) or name


def home_label(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        relative = path.relative_to(Path.home())
    except ValueError:
        return str(path)
    return relative.as_posix() if str(relative) != "." else "~"


def project_folder(claude_home: Path, vault: Path) -> Path:
    # Claude Code names each project folder after its path, with other characters as "-".
    return claude_home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault))


def content_text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content if isinstance(content, list) else []:
        if isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
        elif isinstance(part, dict) and part.get("type") == "image":
            parts.append("[Image attachment; not copied]")
    return "\n".join(parts)


def tag(text: str, name: str) -> str | None:
    found = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return found.group(1).strip() if found else None


def usage_totals(usage: dict[str, dict]) -> dict | None:
    """Sum each API response once; Claude repeats its usage on every content record."""
    if not usage:
        return None
    totals = {key: 0 for key in TOKEN_FIELDS if key != "total"}
    for values in usage.values():
        for key in totals:
            if type(values.get(key)) is int and values[key] >= 0:
                totals[key] += values[key]
    totals["total"] = sum(totals.values())
    return totals


def read_session(path: Path, sidechain: bool = False) -> tuple[dict, list[tuple[str, str, str]], list[dict]]:
    meta: dict = {"cwds": set(), "pull_requests": {}}
    messages: list[list[str]] = []
    events: list[dict] = []
    tools: dict[str, dict] = {}
    usage: dict[str, dict] = {}
    start = last = None
    last_response = None
    # A live writer may have an unfinished last record. Never accept corrupt
    # records in the middle, which could otherwise truncate an existing note.
    lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    placed = 0
    for n, line in enumerate(lines):
        # Remember how many messages preceded each event, for inline activity.
        for event in events[placed:]:
            event["after"] = len(messages)
        placed = len(events)
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if n == len(lines) - 1 and not line.endswith("\n"):
                break
            raise ValueError("invalid session record") from None
        if not isinstance(record, dict):
            raise ValueError("invalid session record")
        kind = record.get("type")
        stamp = record.get("timestamp") if isinstance(record.get("timestamp"), str) else ""
        parsed = parse_activity_time(stamp)
        if parsed and (start is None or parsed < start):
            start = parsed
        if isinstance(record.get("sessionId"), str):
            meta.setdefault("session_id", record["sessionId"])
        for key in ("cwd", "relocatedCwd"):
            if isinstance(record.get(key), str):
                meta["cwds"].add(record[key])
        if isinstance(record.get("entrypoint"), str):
            meta.setdefault("entrypoint", record["entrypoint"])
        if isinstance(record.get("gitBranch"), str) and record["gitBranch"]:
            meta["git_branch"] = record["gitBranch"]
        if kind == "ai-title" and isinstance(record.get("aiTitle"), str):
            meta["ai_title"] = record["aiTitle"]
        elif kind == "custom-title" and isinstance(record.get("customTitle"), str):
            meta["custom_title"] = record["customTitle"]
        elif kind == "pr-link" and isinstance(record.get("prUrl"), str):
            label = f"{record.get('prRepository', 'PR')}#{record.get('prNumber', '')}".rstrip("#")
            meta["pull_requests"][record["prUrl"]] = label
        elif kind == "cost-state":
            try:
                meta["cost"] = max(meta.get("cost", 0.0), float(record.get("totalCostUSD")))
            except (TypeError, ValueError):
                pass
        elif kind == "attachment":
            attachment = record.get("attachment") if isinstance(record.get("attachment"), dict) else {}
            if attachment.get("type") == "edited_text_file" and isinstance(attachment.get("filename"), str):
                events.append({"type": "note", "time": stamp, "callout": "note",
                               "title": f":TwPencil: File changed outside Claude · {inline(Path(attachment['filename']).name)}"})
        elif kind == "system":
            if record.get("subtype") == "api_error":
                events.append({"type": "note", "time": stamp, "callout": "warning", "title": ":TwWarning: API error",
                               "body": str(record.get("content") or "")})
            elif record.get("subtype") == "compact_boundary":
                events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwClamp: Context compacted"})
        if kind not in {"user", "assistant"} or bool(record.get("isSidechain")) != sidechain:
            continue
        if parsed and (last is None or parsed > last):
            last = parsed
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        content = message.get("content")
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else []
        if kind == "assistant":
            response = message.get("id") or record.get("uuid")
            if isinstance(message.get("usage"), dict) and message.get("model") != "<synthetic>":
                usage[response] = message["usage"]
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and str(part.get("text", "")).strip():
                    text = redact(str(part["text"]).strip())
                    if message.get("model") == "<synthetic>":
                        events.append({"type": "note", "time": stamp, "callout": "warning",
                                       "title": ":TwWarning: Claude Code notice", "body": text})
                    elif messages and messages[-1][0] == "assistant" and last_response == response:
                        messages[-1][2] += "\n\n" + text
                    else:
                        messages.append(["assistant", stamp, text])
                elif part.get("type") == "tool_use":
                    event = {"type": "tool", "time": stamp, "name": str(part.get("name", "tool")),
                             "input": part.get("input")}
                    tools[str(part.get("id"))] = event
                    events.append(event)
            last_response = response
            continue
        texts, images = [], 0
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_result":
                event = tools.get(str(part.get("tool_use_id")))
                if event is None:
                    continue
                event["result"] = content_text(part.get("content"))
                event["error"] = bool(part.get("is_error"))
                event["rejected"] = bool(record.get("toolDenialKind"))
                result = record.get("toolUseResult")
                if isinstance(result, dict) and isinstance(result.get("agentId"), str):
                    event["agent"] = result["agentId"]
            elif part.get("type") == "text":
                texts.append(str(part.get("text", "")))
            elif part.get("type") == "image":
                images += 1
        text = "\n".join(texts).strip()
        if record.get("isMeta"):
            if text.startswith("Base directory for this skill:"):
                skill = Path(text.split("\n", 1)[0].split(":", 1)[1].strip()).name
                events.append({"type": "note", "time": stamp, "callout": "note", "title": f":TwBlueBook: Skill loaded · {inline(skill)}",
                               "skill": skill})
            continue
        if text.startswith(("<local-command-caveat>", "<system-reminder>")):
            continue
        if text.startswith("<bash-input>"):
            events.append({"type": "shell", "time": stamp, "input": tag(text, "bash-input") or ""})
        elif text.startswith(("<bash-stdout>", "<bash-stderr>")):
            shell = next((event for event in reversed(events) if event["type"] == "shell"), None)
            if shell is not None and "result" not in shell:
                output = [tag(text, "bash-stdout") or "", tag(text, "bash-stderr") or ""]
                shell["result"] = "\n".join(part for part in output if part)
        elif text.startswith(("<command-name>", "<command-message>")):
            command = " ".join(filter(None, [tag(text, "command-name"), tag(text, "command-args")]))
            if command:
                messages.append(["user", stamp, redact(command)])
        elif text.startswith("<local-command-stdout>"):
            output = tag(text, "local-command-stdout")
            if output:
                events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwKeyboard: Command output", "body": output})
        elif text.startswith("<task-notification>"):
            events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwBell: Background task update", "body": text})
        elif text.startswith("[Request interrupted"):
            events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwStopButton: Interrupted by you"})
        else:
            uploads = tag(text, "uploaded_files")
            if uploads is not None:
                names = [Path(path.strip()).name for path in re.findall(r"<file_path>(.*?)</file_path>", uploads, re.S)]
                events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwPaperclip: Files uploaded",
                               "body": "\n".join(f"- {name}" for name in names), "markdown": True})
                text = re.sub(r"<uploaded_files>.*?</uploaded_files>", "", text, flags=re.S).strip()
            context = tag(text, "copilot-context")
            if context is not None:
                # Editor plugins attach note context this way.
                events.append({"type": "note", "time": stamp, "callout": "note", "title": ":TwPaperclip: Editor context attached", "body": context, "markdown": True})
                text = tag(text, "user-message") or re.sub(r"<copilot-context>.*?</copilot-context>", "", text, flags=re.S).strip()
            text = "\n".join(filter(None, [text] + ["[Image attachment; not copied]"] * images))
            if text:
                messages.append(["user", stamp, redact(text)])
    for event in events[placed:]:
        event["after"] = len(messages)
    meta["timestamp"] = activity_iso(start)
    meta["_last_activity"] = activity_iso(last or start)
    meta["_usage"] = usage_totals(usage)
    meta["_message_counts"] = {
        "claude messages user": sum(role == "user" for role, _, _ in messages),
        "claude messages agent": sum(role == "assistant" for role, _, _ in messages),
        "claude messages total": len(messages),
    }
    tool_events = [event for event in events if event["type"] == "tool"]
    meta["_tool_counts"] = {
        "claude tool calls": len(tool_events),
        "claude tool errors": sum(bool(event.get("error")) and not event.get("rejected") for event in tool_events),
        "claude tool rejections": sum(bool(event.get("rejected")) for event in tool_events),
    }
    meta["_tool_stats"] = tool_stats(events)
    return meta, [tuple(message) for message in messages], events


def usage_summary(usage: dict | None, cost: float | None = None) -> str:
    """Token totals in a teal callout, one icon per figure."""
    if usage is None:
        return "> [!abstract] :TwAbacus: Tokens · usage not recorded\n\n"
    estimate = f" · :TwDollarBanknote: **${cost:,.2f}** est. cost" if cost is not None else ""
    return (
        f"> [!abstract] :TwAbacus: Tokens · **{compact(usage['total'])}** total{estimate}\n"
        f"> :TwInboxTray: {compact(usage['input_tokens'])} input · :TwWritingHand: {compact(usage['cache_creation_input_tokens'])} cache write"
        f" · :TwRecyclingSymbol: {compact(usage['cache_read_input_tokens'])} cache read · :TwOutboxTray: {compact(usage['output_tokens'])} output\n\n"
    )


def set_fields(content: str, updates: dict) -> str:
    """Update only importer-owned frontmatter fields; preserve the rest verbatim."""
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", content, re.S)
    if not match:
        raise ValueError("session note has no frontmatter")
    fields = match.group(1)
    newline = "\r\n" if content.startswith("---\r\n") else "\n"
    for key, value in updates.items():
        field = f"{key}: {json.dumps(value, ensure_ascii=False)}"
        pattern = rf"(?m)^{re.escape(key)}:[^\r\n]*"
        if re.search(pattern, fields):
            fields = re.sub(pattern, lambda _: field, fields)
        else:
            fields += newline + field
    return content[:match.start(1)] + fields + content[match.end(1):]


def heading(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>#|!])", r"\\\1", value)


def sync_note_title(content: str, filename_title: str, title: str | None) -> str:
    """Refresh the imported title while respecting a manually customized one."""
    if not title:
        return content
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", content, re.S)
    if not match:
        raise ValueError("session note has no frontmatter")
    fields = match.group(1)

    def field_value(key: str) -> str | None:
        found = re.search(rf"(?m)^{re.escape(key)}:[ \t]*([^\r\n]*)", fields)
        if not found:
            return None
        try:
            return json.loads(found.group(1))
        except ValueError:
            return found.group(1)
    previous = field_value("claude title")
    managed = {filename_title, previous}
    if field_value("title") in managed:
        fields = re.sub(r"(?m)^title:[^\r\n]*", lambda _: "title: " + json.dumps(title, ensure_ascii=False), fields)
    metadata = "claude title: " + json.dumps(title, ensure_ascii=False)
    if re.search(r"(?m)^claude title:", fields):
        fields = re.sub(r"(?m)^claude title:[^\r\n]*", lambda _: metadata, fields)
    else:
        fields += ("\r\n" if content.startswith("---\r\n") else "\n") + metadata
    tail = content[match.end():]
    # Only the first H1 before the transcript is the generated note heading.
    h1 = re.search(r"(?m)^# ([^\r\n]*)", tail)
    if h1 and h1.group(1) in {heading(value) for value in managed if isinstance(value, str)}:
        tail = tail[:h1.start(1)] + heading(title) + tail[h1.end(1):]
    return content[:match.start(1)] + fields + content[match.end(1):match.end()] + tail


INTROS = {
    "conversation": ("Local Claude Code transcript. The imported area updates automatically. Add your own notes below.", "Conversation"),
    "subagent": ("Local Claude Code subagent transcript. The imported area updates automatically.", "Transcript"),
}


def render(path: Path, kind: str, created: str, body: str, fields: dict, title: str | None,
           banner: str | None = None) -> str:
    body = STYLE(plain_newlines(body))
    block = f"<!-- claude-transcript sha256={transcript_digest(body)} -->\n{body}{END}"
    if path.exists():
        # Preserve CR characters verbatim; universal-newline conversion would
        # incorrectly make an untouched note look edited.
        old = path.read_bytes().decode("utf-8")
        start = BEGIN.search(old)
        # A transcript can quote the importer's own end marker. The final
        # marker closes the generated region; the digest verifies that choice.
        stop = old.rfind(END) if start else -1
        # Notes stamped before link-neutral checksums carry an exact digest.
        if not start or stop < 0 or start.group(1) not in {transcript_digest(old[start.end():stop]), digest(old[start.end():stop])}:
            raise EditedTranscriptError("imported area was edited; preserving note")
        content = old[:start.start()] + block + old[stop + len(END):]
    else:
        intro, section = INTROS[kind]
        art = f"banner: {json.dumps(banner)}\nbanner-height: 200\nbanner-y: 50\n" if banner else ""
        content = (
            f"---\ncreation date: {created}\ntitle: {json.dumps(path.stem)}\ntype: session\ntags: []\naliases: []\n"
            f"{art}---\n\n"
            f"# {path.stem}\n\n{intro}\n\n## {section}\n\n{block}\n\n## My notes\n\n"
        )
    return set_fields(sync_note_title(content, path.stem, title), fields)


def note_link(vault: Path, path: Path, label: str) -> str:
    return f"[[{path.relative_to(vault).with_suffix('').as_posix()}|{link_label(label)}]]"


def session_title(meta: dict, messages: list[tuple[str, str, str]]) -> str | None:
    title = meta.get("custom_title") or meta.get("ai_title")
    if not title:
        first = next((text for role, _, text in messages if role == "user"), "")
        title = first.split("\n", 1)[0][:80]
    return " ".join(redact(title).split()) or None


def plan_session(vault: Path, source: Path, task_index: dict | None = None, link=None, app: dict | None = None,
                 project: str | None = None, folder: Path = FOLDER, user_icon: str = DEFAULT_USER_ICON,
                 hub: Path = HUB) -> list[dict]:
    """Return the notes for one session: the conversation and its subagents.

    Tool activity is nested inside the reply it led to, in collapsed callouts.
    `app` describes a Claude app session, which runs in its own sandbox and is
    imported regardless of its working directory. Without a project label,
    only sessions run inside the vault are imported.
    """
    task_index = task_index or {}
    sid = source.stem
    meta, messages, events = read_session(source)
    if app is None and project is None and not any(Path(cwd).resolve() == vault for cwd in meta["cwds"]):
        return []
    if app is not None:
        project = app.get("project") or "Claude app (no folder)"
    # A session that was named but never used holds only title records and
    # no timestamp; there is nothing to import, so skip it before validating.
    if not messages:
        return []
    if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", sid) or not meta.get("timestamp"):
        raise ValueError("missing or invalid session metadata")
    if meta.get("session_id") not in {None, sid}:
        raise ValueError("session ID does not match its file")
    created = meta["timestamp"][:10]
    folder = vault / folder
    if app and app.get("title"):
        meta["custom_title"] = app["title"]
    title = session_title(meta, messages) or sid
    source_label = SOURCES.get(meta.get("entrypoint"), meta.get("entrypoint") or "unknown")
    conversation = folder / f"{created} Claude {sid}.md"
    parent_link = note_link(vault, conversation, title)
    # The hub link gives every note a graph edge, even one with no other links.
    common = {"claude session": sid, "claude source": source_label, "claude project": project,
              "claude hub": note_link(vault, vault / hub, Path(hub).stem)}
    notes, agent_links = [], {}
    for agent_file in sorted((source.parent / sid / "subagents").glob("agent-*.jsonl")):
        aid = agent_file.stem.removeprefix("agent-")
        if not re.fullmatch(r"[A-Za-z0-9]{4,80}", aid):
            raise ValueError("invalid subagent ID")
        ameta, amessages, aevents = read_session(agent_file, sidechain=True)
        if not amessages and not aevents:
            continue
        try:
            info = json.loads(agent_file.with_name(agent_file.stem + ".meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        info = info if isinstance(info, dict) else {}
        label = " ".join(redact(str(info.get("description") or info.get("agentType") or aid)).split())
        path = folder / "Background" / f"{(ameta['timestamp'] or meta['timestamp'])[:10]} Claude {sid} subagent {aid}.md"
        agent_links[aid] = note_link(vault, path, f"Subagent · {label}")
        body = (
            f"### Parent session\n\n{parent_link}\n\n"
            f"Subagent: **{inline(str(info.get('agentType') or 'unknown'), 60)}** · {inline(label, 120)}\n\n"
            + usage_summary(ameta["_usage"]) + tool_totals(ameta["_tool_counts"])
            + ticket_references(amessages, task_index, vault) + transcript(amessages, aevents, link=link, user_icon=user_icon)
        )
        notes.append({"path": path, "kind": "subagent", "created": path.name[:10], "body": body,
                      "title": f"Subagent · {label}", "stats": ameta["_tool_stats"], "fields": {
                          **common, "claude session kind": "subagent", "claude parent session": parent_link,
                          "claude subagent type": info.get("agentType"), "claude last activity": ameta["_last_activity"],
                          **usage_fields(ameta["_usage"]), **ameta["_message_counts"], **ameta["_tool_counts"]}})
    related = [note_link(vault, note["path"], note["title"]) for note in notes]
    pull_requests = [f"- [{label}]({url})" for url, label in meta["pull_requests"].items() if re.match(r"https://[^\s()]+$", url)]
    if app:
        folders = " · ".join(f":TwFileFolder: {inline(name, 60)}" for name in app["folders"]) or "no folders selected"
        opening = f"Claude app agent-mode session · {folders}\n\n"
    else:
        opening = f"Resume in a terminal: `claude --resume {sid}`\n\n"
    body = (
        opening
        + usage_summary(meta["_usage"], meta.get("cost"))
        + (tool_totals(meta["_tool_counts"]) if events else "")
        + ("### Background records\n\n" + "\n".join(f"- {link}" for link in related) + "\n\n" if related else "")
        + ("### Pull requests\n\n" + "\n".join(pull_requests) + "\n\n" if pull_requests else "")
        + ticket_references(messages, task_index, vault)
        + transcript(messages, events, agent_links, link=link, user_icon=user_icon)
    )
    notes.insert(0, {"path": conversation, "kind": "conversation", "created": created, "body": body, "title": title,
                     "stats": meta["_tool_stats"], "fields": {**common, "claude session kind": "conversation", "claude git branch": meta.get("git_branch"),
                                "claude last activity": meta["_last_activity"], **usage_fields(meta["_usage"]),
                                "claude cost estimate usd": round(meta["cost"], 4) if "cost" in meta else None,
                                **meta["_message_counts"], **meta["_tool_counts"]}})
    return notes


def app_sessions(root: Path) -> list[dict]:
    """Claude app sessions with a transcript; metadata keeps title, folders, and schedule."""
    transcripts = {path.stem: path for path in root.glob("*/*/*/.claude/projects/*/*.jsonl")}
    sessions = []
    for meta_path in sorted(root.glob("*/*/local_*.json")):
        try:
            info = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"Skipped {meta_path.name}: unreadable app metadata", file=sys.stderr)
            continue
        if not isinstance(info, dict) or info.get("cliSessionId") not in transcripts:
            continue
        folders = [folder if isinstance(folder, str) else folder.get("path") if isinstance(folder, dict) else None
                   for folder in info.get("userSelectedFolders") or []]
        sessions.append({
            "transcript": transcripts[info["cliSessionId"]],
            "title": " ".join(redact(str(info.get("title") or "")).split()) or None,
            "scheduled": bool(info.get("scheduledTaskId")) or info.get("sessionType") == "scheduled",
            "failed": bool(info.get("error")),
            "folders": [Path(folder).name for folder in folders if isinstance(folder, str) and folder],
            "project": home_label(next((Path(folder) for folder in folders if isinstance(folder, str) and folder), None)),
        })
    return sessions


def scheduled_run(app: dict) -> dict:
    """One table row per scheduled run: when, which task, and how its report opens."""
    meta, messages, _ = read_session(app["transcript"])
    replies = [text for role, _, text in messages if role == "assistant"]
    report = " ".join(replies[-1].split()) if replies else ""
    first = re.split(r"(?<=[.!?])\s", report, maxsplit=1)[0] if report else ""
    counts = meta["_tool_counts"]
    if app["failed"]:
        status = ":TwCrossMark: failed"
    elif counts["claude tool errors"]:
        status = f":TwWarning: {plural(counts['claude tool errors'], 'tool error')}"
    else:
        status = ":TwCheckMarkButton: completed"
    return {"time": meta["_last_activity"] or "", "task": app["title"] or "Scheduled task", "folders": app["folders"],
            "status": status, "result": first[:240] + ("…" if len(first) > 240 else ""),
            "calls": counts["claude tool calls"], "tokens": (meta["_usage"] or {}).get("total"),
            "session": app["transcript"].stem, "stats": meta["_tool_stats"]}


def runs_note(old: str | None, runs: list[dict], link=None, today: str | None = None) -> str:
    """Replace only the generated runs table; frontmatter and notes are preserved."""
    runs = sorted(runs, key=lambda run: parse_activity_time(run["time"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    def cell(text: str) -> str:
        return markdown_inline(text, link, table=True).replace("|", "\\|").replace("\\\\|", "\\|")
    if runs:
        failed = sum(not run["status"].startswith(":TwCheckMarkButton:") for run in runs)
        tokens = sum(run["tokens"] or 0 for run in runs)
        tasks = {}
        for run in runs:
            tasks[run["task"]] = tasks.get(run["task"], 0) + 1
        mix = " · ".join(f"{count} × {cell(task)}" for task, count in sorted(tasks.items(), key=lambda item: -item[1]))
        table = (f"> [!{'warning' if failed else 'info'}] :TwSpiralCalendar: {plural(len(runs), 'run')} · {mix} · :TwWarning: {failed} with problems"
                 f" · {compact(tokens)} tokens\n\n| Run | Task | Folders | Status | Result | Tool calls | Tokens |\n"
                 "| --- | --- | --- | --- | --- | --- | --- |\n")
        for run in runs:
            table += (f"| {local_time(run['time']) or 'unknown'} | {cell(run['task'])} | {cell(', '.join(run['folders'])) or '—'}"
                      f" | {run['status']} | {cell(run['result'])} | {run['calls']}"
                      f" | {compact(run['tokens']) if run['tokens'] is not None else '—'} |\n")
    else:
        table = "No scheduled runs imported yet.\n"
    block = STYLE(f"{RUNS_BEGIN}\n{table}{RUNS_END}")
    if old is None:
        return STYLE(f"---\ncreation date: {today or date.today().isoformat()}\ntitle: Claude Scheduled Runs\ntype: session\ntags: []\naliases: []\n---\n\n"
                     "# Claude Scheduled Runs\n\nScheduled tasks from the Claude app, newest first. The importer refreshes the table "
                     "and does not create a note per run. **Result** is the first sentence of the run's final reply.\n\n"
                     "## Runs\n\n") + f"{block}\n\n## My notes\n\n"
    if old.count(RUNS_BEGIN) != 1 or old.count(RUNS_END) != 1:
        raise ValueError("scheduled runs markers are missing or ambiguous")
    start = old.index(RUNS_BEGIN)
    return old[:start] + block + old[old.index(RUNS_END, start) + len(RUNS_END):]


def tool_totals(counts: dict) -> str:
    return tool_counts_summary(counts["claude tool calls"], counts["claude tool errors"], counts["claude tool rejections"])


def usage_fields(usage: dict | None) -> dict:
    return {name: usage.get(key) if usage else None for key, name in TOKEN_FIELDS.items()}


def tool_stats(events: list[dict]) -> dict:
    """[calls, errors, rejected] per tool name, and loads per skill, for one session."""
    tools: dict[str, list[int]] = {}
    skills: dict[str, int] = {}
    for event in events:
        if event["type"] == "tool":
            counts = tools.setdefault(event["name"], [0, 0, 0])
            counts[0] += 1
            counts[1] += bool(event.get("error")) and not event.get("rejected")
            counts[2] += bool(event.get("rejected"))
        elif event.get("skill"):
            skills[event["skill"]] = skills.get(event["skill"], 0) + 1
    return {"tools": tools, "skills": skills}


def note_tool_stats(content: str) -> dict:
    """Recover a session's tool stats from its note, for sessions whose log is gone.

    Tool output sits in fenced blocks and may quote other notes, so fenced
    lines are skipped. Names longer than the callout title's limit come back
    truncated.
    """
    block = BEGIN.search(content)
    stop = content.rfind(END)
    if not block or stop < block.end():
        raise ValueError("transcript markers are missing")
    unescape = lambda text: re.sub(r"\\(.)", r"\1", text)  # noqa: E731
    tools: dict[str, list[int]] = {}
    skills: dict[str, int] = {}
    fence = None
    for line in content[block.end():stop].split("\n"):
        text = QUOTE.sub("", line)
        if fence:
            fence = None if text.strip() == fence else fence
            continue
        opening = re.match(r"(`{3,}|~{3,})", text)
        if opening:
            fence = opening.group(1)
            continue
        call = NOTE_TOOL.match(line)
        if call and not call.group(2).startswith("Tool activity"):
            counts = tools.setdefault(unescape(call.group(2)), [0, 0, 0])
            counts[0] += 1
            counts[1] += call.group(1) == "warning"
            counts[2] += call.group(1) == "failure"
        skill = NOTE_SKILL.match(line)
        if skill:
            name = unescape(skill.group(1))
            skills[name] = skills.get(name, 0) + 1
    return {"tools": tools, "skills": skills}


def merge_tool_stats(folder: Path, live: dict[str, dict], old: dict[str, dict]) -> dict[str, dict]:
    """Live sessions replace their entries; notes whose logs are gone keep theirs.

    Keys are note paths relative to the notes folder, or `scheduled/<session>`
    for scheduled runs, which have no note. A note without an entry is read
    once; entries for deleted notes are dropped.
    """
    merged = {key: value for key, value in old.items() if key.startswith("scheduled/") and key not in live}
    for path in sorted(folder.rglob("*.md")) if folder.is_dir() else []:
        key = path.relative_to(folder).as_posix()
        if key in live:
            continue
        if key in old:
            merged[key] = old[key]
            continue
        try:
            content = path.read_bytes().decode("utf-8")
            if not BEGIN.search(content):
                continue
            kind = "subagent" if key.startswith("Background/") else "conversation"
            merged[key] = {"kind": kind, **note_tool_stats(content)}
        except (OSError, ValueError):
            print(f"Skipped tool stats for {path.name}", file=sys.stderr)
    merged.update(live)
    return dict(sorted(merged.items()))


def read_tool_stats(path: Path) -> dict[str, dict]:
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, dict)} if isinstance(data, dict) else {}


def tool_stats_block(ledger: dict[str, dict]) -> str:
    """The hub's all-time tool totals: MCP servers, built-in tools, and skills."""
    sessions = {"conversation": 0, "subagent": 0, "scheduled": 0}
    tools: dict[str, list[int]] = {}
    skills: dict[str, int] = {}
    for entry in ledger.values():
        sessions[entry.get("kind")] = sessions.get(entry.get("kind"), 0) + 1
        for name, counts in (entry.get("tools") or {}).items():
            total = tools.setdefault(name, [0, 0, 0])
            for index in range(3):
                total[index] += counts[index]
        for name, count in (entry.get("skills") or {}).items():
            skills[name] = skills.get(name, 0) + count
    servers: dict[str, dict] = {}
    builtin: dict[str, list[int]] = {}
    for name, counts in tools.items():
        parts = name.split("__", 2)
        if parts[0] == "mcp" and len(parts) == 3:
            server = servers.setdefault(parts[1], {"counts": [0, 0, 0], "tools": {}})
            for index in range(3):
                server["counts"][index] += counts[index]
            server["tools"][parts[2]] = counts[0]
        else:
            builtin[name] = counts
    calls, errors, rejected = (sum(counts[index] for counts in tools.values()) for index in range(3))
    mcp_calls = sum(server["counts"][0] for server in servers.values())
    by_calls = lambda item: (-item[1][0] if isinstance(item[1], list) else -item[1], item[0])  # noqa: E731
    summary = (
        f"> [!abstract] :TwBarChart: All time · {plural(sessions['conversation'], 'conversation')}"
        f" · {plural(sessions['subagent'], 'subagent')} · {plural(sessions['scheduled'], 'scheduled run')}\n"
        f"> **{plural(calls, 'tool call')}** · :TwWarning: {plural(errors, 'error')} · :TwNoEntry: {rejected:,} rejected by you"
        f" · :TwElectricPlug: {plural(mcp_calls, 'MCP call')} to {plural(len(servers), 'server')}"
        f" · :TwBlueBook: {plural(sum(skills.values()), 'skill load')}\n"
    )
    rows = []
    for name, server in sorted(servers.items(), key=lambda item: (-item[1]["counts"][0], item[0])):
        top, top_calls = min(server["tools"].items(), key=lambda item: (-item[1], item[0]))
        c, e, r = server["counts"]
        rows.append(f"> | {code_span(name)} | {c:,} | {e:,} | {r:,} | {len(server['tools'])} | {code_span(top)} ({top_calls:,}) |")
    mcp = (
        "> [!example]+ :TwElectricPlug: MCP servers\n"
        + ("> | Server | Calls | Errors | Rejected | Tools used | Most used |\n> | --- | --- | --- | --- | --- | --- |\n"
           + "\n".join(rows) if rows else "> No MCP calls yet.")
    )
    rows = [f"> > | {code_span(name)} | {c:,} | {e:,} | {r:,} |" for name, (c, e, r) in sorted(builtin.items(), key=by_calls)]
    built = (
        "> [!multi-column]\n>\n> > [!example]+ :TwHammerAndWrench: Built-in tools\n"
        + ("> > | Tool | Calls | Errors | Rejected |\n> > | --- | --- | --- | --- |\n" + "\n".join(rows) if rows else "> > No tool calls yet.")
    )
    rows = [f"> > | {code_span(name)} | {count:,} |" for name, count in sorted(skills.items(), key=by_calls)]
    loaded = (
        ">\n> > [!example]+ :TwBlueBook: Skills\n"
        + ("> > | Skill | Loads |\n> > | --- | --- |\n" + "\n".join(rows) if rows else "> > No skills loaded yet.")
    )
    return STYLE(f"{STATS_BEGIN}\n{summary}\n{mcp}\n\n{built}\n{loaded}\n{STATS_END}")


def replace_tool_stats(old: str, block: str) -> str:
    """Swap in the stats block; a hub without its markers is left alone."""
    if old.count(STATS_BEGIN) == 0 and old.count(STATS_END) == 0:
        return old
    if old.count(STATS_BEGIN) != 1 or old.count(STATS_END) != 1:
        raise ValueError("hub tool stats markers are missing or ambiguous")
    start = old.index(STATS_BEGIN)
    return old[:start] + block + old[old.index(STATS_END, start) + len(STATS_END):]


def hub_sync_status(old: str, matched: int, changed: int, unchanged: int, errors: int,
                    completed_at: datetime | None = None, background: int = 0,
                    edited_notes: list[str] | None = None) -> str:
    """Replace only the hub's status block, even when no sessions changed."""
    if old.count(SYNC_BEGIN) != 1 or old.count(SYNC_END) != 1:
        raise ValueError("hub sync markers are missing or ambiguous")
    start = old.index(SYNC_BEGIN)
    stop = old.index(SYNC_END, start) + len(SYNC_END)
    now = (completed_at or datetime.now(timezone.utc)).astimezone(session_markdown.LOCAL_TZ)
    edited_notes = edited_notes or []
    if errors and changed + unchanged == 0:
        kind, status = "failure", ":TwCrossMark: Failed"
    elif errors or edited_notes:
        kind, status = "warning", ":TwWarning: Partial errors" if errors else ":TwPencil: Edited transcripts skipped"
    elif changed:
        kind, status = "success", ":TwCounterclockwiseArrowsButton: Updated"
    else:
        kind, status = "info", ":TwCheckMarkButton: No changes"
    skipped = f" · {len(edited_notes)} edited skipped" if edited_notes else ""
    warning = ""
    if edited_notes:
        links = " · ".join(f"[[{path}|{link_label(Path(path).stem)}]]" for path in edited_notes)
        warning = f">\n> :TwPencil: Preserved edited transcripts: {links}\n"
    block = STYLE(
        f"{SYNC_BEGIN}\n> [!{kind}]{'-' if warning else ''} Last sync · {status} · {now.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}"
        f" · {matched} checked · {changed} updated · {unchanged} unchanged · {errors} errors · {background} background{skipped}\n"
        f"{warning}{SYNC_END}"
    )
    return old[:start] + block + old[stop:]


def new_hub(hub: Path, folder: Path) -> str:
    """A minimal hub for a vault that has none yet; the starter vault ships a fuller one."""
    return (
        f"---\ntitle: {json.dumps(hub.stem)}\ntype: Hub\ntags:\n  - Hub\n---\n\n# {hub.stem}\n\n"
        f"Claude Code sessions imported into `{folder.as_posix()}/` by `sync_claude_sessions.py`.\n\n"
        f"{SYNC_BEGIN}\n{SYNC_END}\n\n## Tool usage\n\n{STATS_BEGIN}\n{STATS_END}\n"
    )


def write_hub_status(vault: Path, matched: int, changed: int, unchanged: int, errors: int, background: int = 0,
                     edited_notes: list[str] | None = None, hub: Path = HUB, stats: str | None = None,
                     folder: Path = FOLDER) -> None:
    hub = vault / hub
    old = hub.read_bytes().decode("utf-8") if hub.exists() else new_hub(hub, folder)
    new = hub_sync_status(old, matched, changed, unchanged, errors, background=background, edited_notes=edited_notes)
    atomic_write(hub, replace_tool_stats(new, stats) if stats else new)


def split_keys(value: str | None) -> set[str]:
    return {key.strip().upper() for key in (value or "").split(",") if key.strip()}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--vault", help="vault root (default: $VAULT_ROOT, else searched upward from the current directory)")
    parser.add_argument("--claude-home", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))),
                        help="Claude Code's config folder (default: $CLAUDE_CONFIG_DIR, else ~/.claude)")
    parser.add_argument("--app-sessions", type=Path, default=APP_SESSIONS,
                        help="Claude desktop app agent-mode sessions folder (skipped when missing)")
    parser.add_argument("--folder", default=os.environ.get("CLAUDE_SESSIONS_FOLDER", FOLDER.as_posix()),
                        help=f"vault-relative folder for session notes (default: $CLAUDE_SESSIONS_FOLDER, else {FOLDER.as_posix()})")
    parser.add_argument("--hub", help=f"vault-relative hub note (default: <folder>/{HUB_NAME}; created if missing)")
    parser.add_argument("--people-folder", default="People", help="vault-relative people folder for name links (default: People)")
    parser.add_argument("--vault-only", action="store_true", help="import only sessions whose working folder is the vault")
    parser.add_argument("--jira-keys", default=os.environ.get("JIRA_PROJECT_KEYS", ""),
                        help="comma-separated Jira project keys whose ticket IDs get linked, e.g. ABC,OPS "
                             "(default: $JIRA_PROJECT_KEYS; no ticket linking when empty)")
    parser.add_argument("--jira-site", default=os.environ.get("JIRA_SITE", ""),
                        help="Jira site for tickets with no task note, e.g. acme.atlassian.net (default: $JIRA_SITE; "
                             "without it such IDs stay plain text)")
    parser.add_argument("--tasks-folder", default="Tasks", help="vault-relative folder of `type: task` notes for ticket links (default: Tasks)")
    parser.add_argument("--timezone", default=os.environ.get("VAULT_TIMEZONE", ""),
                        help="IANA zone for shown times, e.g. Europe/Berlin (default: $VAULT_TIMEZONE, else the system zone)")
    parser.add_argument("--banner", default="", help="banner image for new session notes (Pixel Banner); default none")
    parser.add_argument("--iconize", action="store_true",
                        help="write Iconize Twemoji shortcodes (:TwWrench:) instead of Unicode emoji; needs the Twemoji pack")
    parser.add_argument("--write", action="store_true", help="apply changes (otherwise preview)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    global STYLE
    args = parse_args(argv)
    STYLE = plain_icons if args.iconize else emojify
    try:
        return run(args)
    finally:
        STYLE = plain_icons


def run(args: argparse.Namespace) -> int:
    vault = find_vault_root(args.vault)
    try:
        set_timezone(args.timezone or None)
    except Exception as exc:  # zoneinfo raises several types for a bad or missing zone
        print(f"Unknown --timezone {args.timezone!r}: {type(exc).__name__}", file=sys.stderr)
        return 2
    notes_folder = Path(args.folder)
    hub = Path(args.hub) if args.hub else notes_folder / HUB_NAME
    keys = split_keys(args.jira_keys)
    projects_root = args.claude_home / "projects"
    if not projects_root.is_dir():
        print(f"Claude projects directory is unavailable: pass --claude-home (looked in {projects_root.parent.name}/projects)", file=sys.stderr)
        if args.write:
            write_hub_status(vault, 0, 0, 0, 1, hub=hub, folder=notes_folder)
        return 1
    # Lock is outside the vault and contains no conversation data.
    with lock_path("claude", vault).open("a") as lock:
        if not try_lock(lock):
            return 0
        try:
            task_index = ticket_index(vault, args.tasks_folder, keys) if keys else {}
            people, owner = people_index(vault, args.people_folder)
            linker = chain_linkers(ticket_linker(task_index, keys, vault, args.jira_site or None) if keys else None,
                                   people_linker(people, vault))
        except (OSError, ValueError) as exc:
            print(f"Task or people index unavailable: {type(exc).__name__}", file=sys.stderr)
            if args.write:
                write_hub_status(vault, 0, 0, 0, 1, hub=hub, folder=notes_folder)
            return 1
        icon = owner.get("icon", "")
        # The owner's own Iconize icon (`icon` on the relationship: me note) only renders with Iconize.
        custom = args.iconize and re.fullmatch(r"[A-Z][a-z][A-Za-z0-9]+", icon)
        user_icon = f":{icon}:" if custom else DEFAULT_USER_ICON
        changed = unchanged = matched = errors = background = 0
        edited_notes = []
        live_stats: dict[str, dict] = {}
        # Claude Code sessions from every project, then Claude app sessions.
        apps = app_sessions(args.app_sessions) if args.app_sessions.is_dir() else []
        planned = []
        for folder in sorted(path for path in projects_root.iterdir() if path.is_dir()):
            label = None if args.vault_only else project_label(folder.name)
            planned += [(source, None, label) for source in sorted(folder.glob("*.jsonl"))]
        planned += [(app["transcript"], app, None) for app in apps if not app["scheduled"]]
        runs = []
        for app in apps:
            if app["scheduled"]:
                try:
                    runs.append(scheduled_run(app))
                    live_stats[f"scheduled/{runs[-1]['session']}"] = {"kind": "scheduled", **runs[-1]["stats"]}
                except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                    print(f"Skipped scheduled run {app['transcript'].name}: {type(exc).__name__}", file=sys.stderr)
                    errors += 1
        for source, app, project in planned:
            try:
                notes = plan_session(vault, source, task_index, linker, app, project, notes_folder, user_icon, hub)
            except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                # Do not print malformed records or their content.
                print(f"Skipped {source.name}: {type(exc).__name__}", file=sys.stderr)
                errors += 1
                continue
            for note in notes:
                target = note["path"]
                live_stats[target.relative_to(vault / notes_folder).as_posix()] = {"kind": note["kind"], **note["stats"]}
                try:
                    matched += 1
                    background += note["kind"] != "conversation"
                    content = render(target, note["kind"], note["created"], note["body"], note["fields"], note["title"],
                                     args.banner or None)
                    if target.exists() and target.read_bytes().decode("utf-8") == content:
                        unchanged += 1
                        continue
                    print(f"{'Write' if args.write else 'Would write'}: {target.relative_to(vault).as_posix()} ({len(content.encode()) // 1024} KB)")
                    if args.write:
                        atomic_write(target, content)
                    changed += 1
                except EditedTranscriptError:
                    edited_notes.append(target.relative_to(vault).with_suffix("").as_posix())
                    print(f"Preserved edited transcript: {target.relative_to(vault).as_posix()}", file=sys.stderr)
                except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                    print(f"Skipped {target.name}: {type(exc).__name__}", file=sys.stderr)
                    errors += 1
        if apps:
            try:
                runs_path = vault / notes_folder / RUNS_NAME
                old_runs = runs_path.read_bytes().decode("utf-8") if runs_path.exists() else None
                new_runs = runs_note(old_runs, runs, linker)
                if new_runs != old_runs:
                    print(f"{'Write' if args.write else 'Would write'}: {(notes_folder / RUNS_NAME).as_posix()} ({len(runs)} runs)")
                    if args.write:
                        atomic_write(runs_path, new_runs)
            except (OSError, ValueError) as exc:
                print(f"Scheduled runs update failed: {type(exc).__name__}", file=sys.stderr)
                errors += 1
        stats_block = None
        try:
            stats_path = vault / notes_folder / STATS_NAME
            old_ledger = read_tool_stats(stats_path)
            ledger = merge_tool_stats(vault / notes_folder, live_stats, old_ledger)
            stats_block = tool_stats_block(ledger)
            if ledger != old_ledger:
                print(f"{'Write' if args.write else 'Would write'}: {(notes_folder / STATS_NAME).as_posix()} ({len(ledger)} sessions)")
                if args.write:
                    atomic_write(stats_path, json.dumps(ledger, indent=1, sort_keys=True) + "\n")
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            print(f"Tool stats update failed: {type(exc).__name__}", file=sys.stderr)
            errors += 1
        if args.write:
            try:
                write_hub_status(vault, matched, changed, unchanged, errors, background, edited_notes, hub, stats_block, notes_folder)
                print("Updated hub sync status.")
            except (OSError, ValueError) as exc:
                print(f"Hub status update failed: {type(exc).__name__}", file=sys.stderr)
                errors += 1
        else:
            print("Would update the hub sync status on a write run.")
        print(f"Matched {matched}; {'written' if args.write else 'planned'} {changed}; unchanged {unchanged}; background {background}; app sessions {sum(not app['scheduled'] for app in apps)}; scheduled runs {len(runs)}; edited skipped {len(edited_notes)}; errors {errors}.")
        return 1 if errors or edited_notes else 0


if __name__ == "__main__":
    raise SystemExit(main())
