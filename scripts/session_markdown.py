"""Shared helpers for imported Claude Code session transcripts.

Rendering keeps the transcript inert in the vault: wiki-links, tags, tasks,
plugin queries and Templater commands in a message show as text instead of
becoming live vault content. The module also holds the small file, lock and
linking helpers the importer needs (people names and, optionally, ticket IDs).
Standard library only.
"""
from __future__ import annotations

from datetime import datetime, timezone, tzinfo
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


# ---------- time ----------

# None means the machine's local zone; set_timezone() picks an IANA zone instead.
LOCAL_TZ: tzinfo | None = None


def set_timezone(name: str | None) -> None:
    """Show times in an IANA zone such as "Europe/Berlin" (default: the system zone)."""
    global LOCAL_TZ
    if not name:
        LOCAL_TZ = None
        return
    from zoneinfo import ZoneInfo  # Windows needs the tzdata package for this.
    LOCAL_TZ = ZoneInfo(name)


def parse_activity_time(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


def activity_iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z") if value else None


def local_time(timestamp: str) -> str:
    parsed = parse_activity_time(timestamp)
    if not parsed:
        return ""
    local = parsed.astimezone(LOCAL_TZ)
    return f"{local.strftime('%b')} {local.day}, {local.year} · {local.strftime('%I:%M %p %Z').lstrip('0').strip()}"


# ---------- icons ----------

# Decorative icons are written as Iconize Twemoji shortcodes. With emoji style
# they become plain Unicode emoji, which render without Iconize.
EMOJI = {
    "TwAbacus": "🧮", "TwBarChart": "📊", "TwBell": "🔔", "TwBlueBook": "📘", "TwBustInSilhouette": "👤",
    "TwCheckMarkButton": "✅", "TwClamp": "🗜️", "TwCounterclockwiseArrowsButton": "🔄", "TwCrossMark": "❌",
    "TwDollarBanknote": "💵", "TwElectricPlug": "🔌", "TwFileFolder": "📁", "TwFramedPicture": "🖼️",
    "TwHammerAndWrench": "🛠️", "TwHeavyDollarSign": "💲", "TwInboxTray": "📥", "TwKeyboard": "⌨️",
    "TwNoEntry": "⛔", "TwOutboxTray": "📤", "TwPaperclip": "📎", "TwPencil": "✏️", "TwPushpin": "📌",
    "TwRecyclingSymbol": "♻️", "TwRobot": "🤖", "TwSpiralCalendar": "🗓️", "TwStopButton": "⏹️",
    "TwWarning": "⚠️", "TwWrench": "🔧", "TwWritingHand": "✍️",
}
SHORTCODE = re.compile(r":(Tw[A-Za-z]+):")


def emojify(text: str) -> str:
    """Swap the importer's own shortcodes for Unicode emoji; unknown ones stay as they are."""
    return SHORTCODE.sub(lambda m: EMOJI.get(m.group(1), m.group(0)), text)


def icon_pattern(name: str) -> str:
    """Regex matching an icon in either style, for reading notes back."""
    return f"(?::{name}:|{re.escape(EMOJI[name])})"


# ---------- redaction ----------

def redact_common(text: str) -> str:
    """Best-effort common credentials; intentionally not a general secret scanner."""
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", text, flags=re.S)
    text = re.sub(r"\b(?:sk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|ak_[A-Z0-9]{24,})\b", "[REDACTED TOKEN]", text)
    text = re.sub(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]{16,}", r"\1[REDACTED]", text)
    return re.sub(r'''(?im)(\b(?:[A-Z0-9_]*(?:API_KEY|ACCESS_TOKEN|SECRET_ACCESS_KEY|PASSWORD)|api[_-]?key|access[_-]?token|secret|password)\b\s*[:=]\s*)(["']?)[^\s"',;]{8,}\2''', r"\1[REDACTED]", text)


def redact(text: str) -> str:
    """Common credentials plus formats common in tool output; best effort, not a secret scanner."""
    text = redact_common(text)
    # Private keys cut off before their END line, or escaped onto one line inside JSON.
    text = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[^\n]*(?:\n[ \t>]*[A-Za-z0-9+/=]{16,}[ \t]*)*",
                  "[REDACTED PRIVATE KEY]", text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "[REDACTED JWT]", text)
    text = re.sub(r"\b(?:ATATT[A-Za-z0-9_=-]{20,}|xox[abeprs]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_-]{20,})", "[REDACTED TOKEN]", text)
    return re.sub(
        r"(?im)^(\s*-?\s*(?:client-key-data|client-certificate-data|token|aws_secret_access_key|aws_session_token)\s*[:=]\s*)\S{8,}",
        r"\1[REDACTED]", text,
    )


# ---------- inert Markdown ----------

def literal(text: str, language: str = "text") -> str:
    # Literal text avoids executing copied Dataview/Tasks blocks or making
    # tool output into real vault links and tasks.
    longest = max((len(m.group()) for m in re.finditer(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{no_dataview(no_templater(text))}\n{fence}"


def no_dataview(text: str) -> str:
    # Dataview runs "= …" and "$= …" queries in code elements, including fenced
    # blocks inside callouts; a leading zero-width space keeps the text literal.
    return "\u200b" + text if text.lstrip().startswith(("=", "$=")) else text


def no_templater(text: str) -> str:
    # Templater parses raw file text, including code blocks.
    return text.replace("<%", "<\u200b%")


def code_span(text: str) -> str:
    longest = max((len(m.group()) for m in re.finditer(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{no_dataview(no_templater(text))}{pad}{ticks}"


MD_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
CODE_SPAN = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
ACTIVE_FENCES = {"dataview", "dataviewjs", "tasks", "query", "base", "bases", "templater"}


def inert(text: str) -> str:
    """Escape prose that Obsidian or plugins would turn into live vault content."""
    text = text.replace("[[", "\\[\\[")
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", lambda m: f"[:TwFramedPicture: {m.group(1) or 'image'}]({m.group(2)})", text)
    # Relative Markdown links would create backlinks; URLs and #anchors stay clickable.
    text = re.sub(r"(?<!\\)\[([^\]]*)\]\(([^)\s]*)\)",
                  lambda m: m.group(0) if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:|#", m.group(2)) else "\\" + m.group(0), text)
    text = re.sub(r"<(?!https?://)(?=[A-Za-z/!?%])", r"\\<", text)
    text = text.replace("$", "\\$").replace("%%", "\\%\\%")
    return re.sub(r"(?<![\w\\&/#])#(?=[\w/-]*[A-Za-z_/-])[\w/-]+", lambda m: "\\" + m.group(0), text)


def markdown_inline(text: str, link=None, table: bool = False) -> str:
    """Escape prose outside code spans; `link` may then add links to the escaped prose."""
    def prose(segment: str) -> str:
        return link(inert(segment), table) if link else inert(segment)
    out, pos = [], 0
    for match in CODE_SPAN.finditer(text):
        out.append(prose(text[pos:match.start()]))
        body = match.group(2)
        if len(body) > 2 and body[0] == body[-1] == " " and body.strip():
            body = body[1:-1]
        out.append(code_span(body))
        pos = match.end()
    out.append(prose(text[pos:]))
    return "".join(out)


def markdown(text: str, link=None) -> str:
    """Render message Markdown while keeping it inert in the vault.

    Formatting, lists, tables, and code blocks render. Wiki-links, embeds,
    tags, tasks, plugin queries, math, comments, HTML, and Templater commands
    display as text, and headings become bold so the note outline stays intact.
    """
    lines, fence, first = [], None, False
    for line in no_templater(text).split("\n"):
        match = MD_FENCE.match(line)
        if fence:
            closing = match and match.group(2)[0] == fence[0] and len(match.group(2)) >= len(fence) and not match.group(3).strip()
            lines.append(no_dataview(line) if first and not closing else line)
            first = False
            if closing:
                fence = None
            continue
        if match:
            fence, first = match.group(2), True
            if match.group(3).strip().split(" ", 1)[0].lower() in ACTIVE_FENCES:
                line = f"{match.group(1)}{fence}text"
            lines.append(line)
            continue
        heading = re.match(r"^ {0,3}#{1,6}[ \t]+(.*?)[ \t#]*$", line)
        if heading:
            if heading.group(1):
                lines += [f"**{markdown_inline(heading.group(1), link)}**", ""]
            continue
        # Checkboxes would otherwise appear in Tasks and Dataview queries.
        line = re.sub(r"^(\s*(?:[-*+]|\d+[.)])\s+)\[(.)\](?=\s|$)",
                      lambda m: m.group(1) + ("☐" if m.group(2) == " " else "☑"), line)
        # Wiki-link aliases need an escaped pipe inside table rows.
        lines.append(markdown_inline(line, link, line.lstrip().startswith("|")))
    if fence:
        # Close a fence left open so it cannot swallow the rest of the note.
        lines.append(fence)
    return "\n".join(lines)


# ---------- tool calls ----------

# Tool inputs and results are capped; full records remain in Claude Code's own logs.
CAP_LINES = 40
CAP_LINE_CHARS = 400
CAP_CHARS = 6000

# Results of calls that touch these files are never copied.
PROTECTED = re.compile(
    r"obsidian-local-rest-api/data\.json|(?<![\w.-])\.env(?:\.[\w-]+)?(?![\w-])|\.aws/credentials|\.kube/config"
    r"|\.netrc|\.claude/\.credentials"
)

SAFE_INPUT_KEYS = {"command", "description", "file_path", "path", "pattern", "glob", "url"}


def callout(kind: str, title: str, body: str = "", fold: str = "+") -> str:
    if not body:
        return f"> [!{kind}] {title}\n"
    quoted = "\n".join("> " + line if line else ">" for line in body.split("\n"))
    return f"> [!{kind}]{fold} {title}\n>\n{quoted}\n"


def inline(text: str, limit: int = 80) -> str:
    """One-line callout title text with Markdown and link syntax escaped."""
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return re.sub(r"([\\`*_{}\[\]<>#|!=~$])", r"\\\1", text)


def cap(text: str) -> str:
    lines = text.split("\n")
    kept, size = [], 0
    for line in lines[:CAP_LINES]:
        if len(line) > CAP_LINE_CHARS:
            line = line[:CAP_LINE_CHARS] + " …"
        if size + len(line) > CAP_CHARS:
            break
        kept.append(line)
        size += len(line) + 1
    omitted = len(lines) - len(kept)
    if omitted:
        kept.append(f"… {omitted} more line{'s' if omitted != 1 else ''} not copied")
    return "\n".join(kept)


LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "typescript", ".json": "json", ".md": "markdown",
             ".yaml": "yaml", ".yml": "yaml", ".sh": "bash", ".toml": "toml", ".go": "go", ".base": "yaml",
             ".canvas": "json", ".css": "css", ".html": "html", ".plist": "xml", ".xml": "xml"}


def format_input(name: str, value) -> str:
    """Show commands, edits, and written files as highlighted code; other fields as a list."""
    if not isinstance(value, dict):
        return literal(cap(redact(json.dumps(value, ensure_ascii=False))))
    value = dict(value)
    blocks = []
    if name == "Bash" and isinstance(value.get("command"), str):
        blocks.append(literal(cap(redact(value.pop("command"))), "bash"))
        value.pop("description", None)  # Already in the callout title.
    elif name == "Edit" and isinstance(value.get("old_string"), str) and isinstance(value.get("new_string"), str):
        diff = [f"- {line}" for line in value.pop("old_string").split("\n")]
        diff += [f"+ {line}" for line in value.pop("new_string").split("\n")]
        blocks.append(literal(cap(redact("\n".join(diff))), "diff"))
    elif isinstance(value.get("script"), str):
        # Tools that take a whole script as input.
        blocks.append(literal(cap(redact(value.pop("script"))), "javascript"))
    elif name == "Write" and isinstance(value.get("content"), str):
        language = LANGUAGES.get(Path(str(value.get("file_path", ""))).suffix.lower(), "text")
        blocks.append(literal(cap(redact(value.pop("content"))), language))
    rows = []
    for key, item in value.items():
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        if "\n" in text or len(text) > CAP_LINE_CHARS:
            blocks.append(f"**{inline(str(key), 60)}**\n\n" + literal(cap(redact(text))))
        else:
            rows.append(f"- **{inline(str(key), 60)}**: {code_span(redact(text))}")
    return "\n\n".join(filter(None, ["\n".join(rows)] + blocks))


def compact(value: int) -> str:
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if value >= size:
            return f"{value / size:.1f}".rstrip("0").rstrip(".") + suffix
    return str(value)


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'s' if count != 1 else ''}"


def tool_summary(name: str, value) -> str:
    if isinstance(value, dict):
        for key in ("description", "command", "file_path", "path", "pattern", "url", "query", "skill", "prompt"):
            if isinstance(value.get(key), str) and value[key].strip():
                if key in {"file_path", "path"}:
                    return Path(value[key]).name or value[key]
                return value[key].strip().split("\n", 1)[0]
    return ""


def scrub_protected(text: str) -> str:
    """Drop output lines from protected files, such as a search that matched inside them."""
    return "\n".join("[line from a protected file omitted]" if PROTECTED.search(line) else line for line in text.split("\n"))


def render_event(event: dict, agent_links: dict[str, str] | None = None) -> str:
    when = local_time(event.get("time", ""))
    if event["type"] == "note":
        title = f"{event['title']} · {when}" if when else event["title"]
        if not event.get("body"):
            body = ""
        elif event.get("markdown"):
            body = markdown(cap(redact(event["body"])))
        else:
            body = literal(cap(redact(event["body"])))
        return callout(event["callout"], title, body, "-")
    if event["type"] == "shell":
        summary, value, protected = event["input"], event["input"], bool(PROTECTED.search(event["input"]))
        label, kind = ":TwHeavyDollarSign: Your shell command", "question"
    else:
        value = event.get("input")
        protected = bool(PROTECTED.search(json.dumps(value, ensure_ascii=False)))
        if protected and isinstance(value, dict):
            value = {key: item for key, item in value.items() if key in SAFE_INPUT_KEYS}
        summary = event.get("summary") or tool_summary(event["name"], value)
        label = f":TwWrench: {inline(event['name'], 60)}"
        kind = "failure" if event.get("rejected") else "warning" if event.get("error") else "example"
    title = " · ".join(filter(None, [label, inline(redact(summary)), when]))
    body = literal(cap(redact(value)), "bash") if isinstance(value, str) else format_input(event["name"], value)
    link = (agent_links or {}).get(event.get("agent", ""))
    if link:
        body = f"Subagent transcript: {link}\n\n" + body
    if "result" not in event:
        body += "\n\n**Result** · not recorded yet"
    elif protected:
        body += "\n\n**Result** · omitted because the call references a protected file"
    else:
        status = " · rejected by you" if event.get("rejected") else " · error" if event.get("error") else ""
        result = scrub_protected(event["result"]).strip()
        body += f"\n\n**Result**{status}\n\n" + (literal(cap(redact(result))) if result else "(no output)")
    return callout(kind, title, body, "-")


def tool_group(events: list[dict], agent_links: dict[str, str] | None = None, label: str = ":TwWrench: Tool activity") -> str:
    """One collapsed callout holding a reply's tool calls, oldest first, each collapsed too."""
    calls = [event for event in events if event["type"] == "tool"]
    rejected = sum(bool(event.get("rejected")) for event in calls)
    errors = sum(bool(event.get("error")) and not event.get("rejected") for event in calls)
    others = len(events) - len(calls)
    counts = [plural(len(calls), "call")] if calls else []
    counts += [f":TwWarning: {plural(errors, 'error')}"] if errors else []
    counts += [f":TwNoEntry: {rejected:,} rejected by you"] if rejected else []
    counts += [f":TwPushpin: {plural(others, 'event')}"] if others else []
    kind = "failure" if rejected else "warning" if errors else "example"
    body = "\n".join(render_event(event, agent_links) for event in events)
    return callout(kind, " · ".join([label] + counts), body, "-")


def transcript(messages: list[tuple[str, str, str]], events: list[dict] | None = None,
               agent_links: dict[str, str] | None = None, agent: str = "Claude", link=None,
               user_icon: str = ":TwBustInSilhouette:") -> str:
    """Render messages newest first; with events, nest each reply's tool activity inside it."""
    groups: dict[int, list[dict]] = {}
    trailing = []
    for event in events or []:
        # Activity belongs to the next reply it led to.
        target = next((index for index in range(event.get("after", len(messages)), len(messages))
                       if messages[index][0] == "assistant"), None)
        if target is None:
            trailing.append(event)
        else:
            groups.setdefault(target, []).append(event)
    sections = [tool_group(trailing, agent_links, ":TwWrench: Tool activity after the latest reply")] if trailing else []
    # Records arrive in conversation order. Reverse them so the latest
    # message is first, including when timestamps are equal or absent.
    for index in reversed(range(len(messages))):
        role, timestamp, text = messages[index]
        label = f"{user_icon} User (you)" if role == "user" else f":TwRobot: Agent ({agent})"
        when = local_time(timestamp) or timestamp
        body = markdown(text, link)
        if index in groups:
            body = tool_group(groups[index], agent_links) + "\n" + body
        sections.append(callout("question" if role == "user" else "info", f"{label} · {when}" if when else label, body))
    return "\n".join(sections) + "\n" if sections else ""


def tool_counts_summary(calls: int, errors: int, rejected: int = 0) -> str:
    """Tool totals; the callout turns amber for errors and red for rejected calls."""
    succeeded = calls - errors - rejected
    kind = "failure" if rejected else "warning" if errors else "success"
    parts = [f":TwCheckMarkButton: {succeeded:,} succeeded"]
    parts += [f":TwWarning: {plural(errors, 'error')}"] if errors else []
    parts += [f":TwNoEntry: {rejected:,} rejected by you"] if rejected else []
    return f"> [!{kind}] :TwWrench: **{plural(calls, 'tool call')}** · " + " · ".join(parts) + "\n\n"


# ---------- files and locking ----------

def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def plain_newlines(text: str) -> str:
    """Write transcripts with LF only: Obsidian strips CR characters when it
    saves a note, which would break the digest and make the note look edited."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="" keeps LF on Windows; CRLF would break transcript digests.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(content)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def lock_path(name: str, vault: Path) -> Path:
    user = os.getuid() if hasattr(os, "getuid") else os.environ.get("USERNAME", "user")
    return Path(tempfile.gettempdir()) / f"{name}-obsidian-{user}-{digest(str(vault))[:12]}.lock"


def try_lock(stream) -> bool:
    """Take an exclusive, non-blocking lock on an open file; False when another run holds it."""
    if fcntl:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    stream.seek(0)
    try:
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


# ---------- linking ----------

def link_label(title: str) -> str:
    return title.replace("|", "¦").replace("[", "［").replace("]", "］")


# Existing links and URLs, including links that inert() escaped, are left alone.
LINKED_SPAN = re.compile(r"\\?\[[^\]\n]*\]\([^)\n]*\)|\\\[\\\[.*?\]\]|\[\[.*?\]\]|<?https?://[^\s)>\]]+")
# Characters with special meanings in Obsidian link targets.
BAD_TARGET = set("[]|#\n\r")


def frontmatter_block(path: Path) -> str | None:
    found = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", path.read_text(encoding="utf-8"), re.S)
    return found.group(1) if found else None


def frontmatter_list(frontmatter: str, key: str) -> list[str]:
    """A YAML list property in block (`- item`) or inline (`[a, b]`) form."""
    inline_list = re.search(rf"(?m)^{re.escape(key)}:[ \t]*\[(.*)\][ \t]*$", frontmatter)
    if inline_list:
        return [item.strip(" \"'") for item in inline_list.group(1).split(",") if item.strip(" \"'")]
    block = re.search(rf"(?m)^{re.escape(key)}:[ \t]*\r?\n((?:[ \t]+-[^\n]*\n?)+)", frontmatter + "\n")
    return [line.strip()[1:].strip(" \"'") for line in block.group(1).splitlines() if line.strip()] if block else []


def frontmatter_value(frontmatter: str, key: str) -> str:
    found = re.search(rf"(?m)^{re.escape(key)}:[ \t]*(.*?)\r?$", frontmatter)
    return found.group(1).strip(" \"'") if found else ""


def chain_linkers(*linkers):
    """Apply linkers in order; later ones skip links the earlier ones added."""
    active = [linker for linker in linkers if linker]
    if not active:
        return None

    def link(text: str, table: bool = False) -> str:
        for linker in active:
            text = linker(text, table)
        return text
    return link


def outside_links(text: str, replace) -> str:
    """Apply `replace` to the text between existing links and URLs."""
    out, pos = [], 0
    for span in LINKED_SPAN.finditer(text):
        out.append(replace(text[pos:span.start()]))
        out.append(span.group())
        pos = span.end()
    out.append(replace(text[pos:]))
    return "".join(out)


# Aliases that are pronouns rather than names.
NOT_NAMES = {"Her", "Him", "Me", "Myself", "Them", "You"}
# First names that are also common words; these link only as full names or explicit aliases.
WORD_NAMES = {"April", "August", "Bill", "Chase", "Dawn", "Drew", "Faith", "Frank", "Grant", "Guy", "Hope", "Joy",
              "June", "Mark", "May", "Rose", "Will"}


def people_index(vault: Path, folder: str | Path = "People") -> tuple[dict[str, Path], dict]:
    """Map unambiguous person names to their notes, and return the owner's note (`relationship: me`).

    People are notes under `folder` tagged `person`. Terms are each note's
    name, `name:` property and explicit aliases, plus a first name that only
    one person has. A term two people share links to neither. The owner is
    left unlinked: in transcripts they are "you". The owner's names, aliases
    and first name stay unlinked even when someone else shares them.
    """
    explicit: dict[str, set[Path]] = {}
    firsts: dict[str, set[Path]] = {}
    reserved: set[str] = set()
    owner: dict = {}
    root = vault / folder
    for path in sorted(root.rglob("*.md")) if root.is_dir() else []:
        frontmatter = frontmatter_block(path)
        if frontmatter is None or "person" not in frontmatter_list(frontmatter, "tags"):
            continue
        if frontmatter_value(frontmatter, "relationship").lower() == "me":
            owner = {"path": path, "icon": frontmatter_value(frontmatter, "icon")}
            reserved.update({path.stem, path.stem.split()[0], frontmatter_value(frontmatter, "name"), *frontmatter_list(frontmatter, "aliases")})
            continue
        names = {path.stem, frontmatter_value(frontmatter, "name"), *frontmatter_list(frontmatter, "aliases")}
        for name in names:
            if len(name) >= 3 and name[0].isupper() and name not in NOT_NAMES:
                explicit.setdefault(name, set()).add(path)
        if " " in path.stem:
            firsts.setdefault(path.stem.split()[0], set()).add(path)
    index = {name: next(iter(paths)) for name, paths in explicit.items() if len(paths) == 1 and name not in reserved}
    for name, paths in firsts.items():
        if len(paths) == 1 and name not in explicit and name not in reserved and name not in WORD_NAMES and len(name) >= 3 and name[0].isupper():
            index[name] = next(iter(paths))
    return index, owner


def people_linker(index: dict[str, Path], vault: Path):
    """Link person names in message prose to their notes, leaving existing links, URLs, and emails alone."""
    targets = {name: path.relative_to(vault).with_suffix("").as_posix() for name, path in index.items()}
    targets = {name: target for name, target in targets.items() if not BAD_TARGET & set(target)}
    if not targets:
        return None
    # Longest names first, so a full name wins over its first name.
    pattern = re.compile(r"(?<![\w@./\\-])(" + "|".join(map(re.escape, sorted(targets, key=len, reverse=True))) + r")(?![\w@-])")

    def link(text: str, table: bool = False) -> str:
        separator = "\\|" if table else "|"
        return outside_links(text, lambda part: pattern.sub(lambda m: f"[[{targets[m.group(1)]}{separator}{m.group(1)}]]", part))
    return link


# Ticket IDs in prose: not inside paths, branch names, or longer identifiers.
TICKET_MENTION = re.compile(r"(?<![\w/.\\-])([A-Z][A-Z0-9]*-[0-9]+)(?![\w-])")
TICKET_ID = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]*-[0-9]+)(?![A-Za-z0-9])")


def ticket_index(vault: Path, folder: str | Path, keys: set[str]) -> dict[str, list[Path]]:
    """Map ticket IDs to their task notes (`type: task` under `folder`).

    A note's ID comes from the `/browse/<ID>` in its `url` property, else from
    its filename. Only IDs whose project key is in `keys` count; tickets merely
    mentioned in a task body are never indexed.
    """
    index: dict[str, list[Path]] = {}
    root = vault / folder
    for path in sorted(root.rglob("*.md")) if root.is_dir() else []:
        frontmatter = frontmatter_block(path)
        if frontmatter is None or frontmatter_value(frontmatter, "type").lower() != "task":
            continue
        url_id = re.search(r"/browse/([A-Z][A-Z0-9]*-[0-9]+)(?=$|[^A-Za-z0-9])", frontmatter_value(frontmatter, "url"))
        ids = [url_id.group(1)] if url_id else TICKET_ID.findall(path.stem)
        for ticket in set(ids):
            if ticket.split("-", 1)[0] in keys:
                index.setdefault(ticket, []).append(path)
    return index


def ticket_linker(index: dict[str, list[Path]], keys: set[str], vault: Path, site: str | None = None):
    """Link ticket IDs in message prose: the vault task note when one exists, else `<site>/browse/<ID>`."""
    base = None
    if site:
        base = site.rstrip("/") if re.match(r"https?://", site) else "https://" + site.rstrip("/")

    def ticket_link(match: re.Match, table: bool) -> str:
        ticket = match.group(1)
        if ticket.split("-", 1)[0] not in keys:
            return ticket
        for path in index.get(ticket, []):
            target = path.relative_to(vault).with_suffix("").as_posix()
            if not BAD_TARGET & set(target):
                separator = "\\|" if table else "|"
                return f"[[{target}{separator}{ticket}]]"
        return f"[{ticket}]({base}/browse/{ticket})" if base else ticket

    def linked(segment: str, table: bool) -> str:
        # A bracketed ID such as [ABC-12] would otherwise become [[[…]]].
        segment = re.sub(r"\[([A-Z][A-Z0-9]*-[0-9]+)\](?!\()", r"\1", segment)
        return TICKET_MENTION.sub(lambda m: ticket_link(m, table), segment)

    def link(text: str, table: bool = False) -> str:
        return outside_links(text, lambda part: linked(part, table))
    return link


def ticket_references(messages: list[tuple[str, str, str]], index: dict[str, list[Path]], vault: Path) -> str:
    """A "Related tasks" list of the indexed task notes a conversation mentions."""
    mentioned = {ticket for _, _, text in messages for ticket in TICKET_ID.findall(text)}
    links = []
    for ticket in sorted(mentioned & index.keys()):
        for path in index[ticket]:
            target = path.relative_to(vault).with_suffix("").as_posix()
            if BAD_TARGET & set(target):
                continue
            links.append(f"- [[{target}|{ticket} — {link_label(path.stem)}]]")
    if not links:
        return ""
    return "### Related tasks\n\n" + "\n".join(links) + "\n\n"
