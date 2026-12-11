<%*
// Quick task capture: pick an icon, type the task, optionally set a priority, tag and due date.
// Insert it with Templater: Insert template (or bind a hotkey to "Templates/Task Capture.md").
// The icons are Iconize Twemoji shortcodes (add the Twemoji pack, see docs/aesthetics.md); without
// Iconize they show as text, so swap them for plain emoji if you don't use it. The tags match
// tags.work and tags.personal in .vault-skills.yaml; edit the list to match yours.
const icons = [
  [":TwPushpin: General", ":TwPushpin:"],
  [":TwHammer: Build or add", ":TwHammer:"],
  [":TwWrench: Fix", ":TwWrench:"],
  [":TwBug: Bug", ":TwBug:"],
  [":TwMagnifyingGlassTiltedLeft: Check or test", ":TwMagnifyingGlassTiltedLeft:"],
  [":TwEyes: Review", ":TwEyes:"],
  [":TwSpeechBalloon: Reply or message", ":TwSpeechBalloon:"],
  [":TwRocket: Run, release or deploy", ":TwRocket:"],
  [":TwMemo: Write or document", ":TwMemo:"],
  [":TwPackage: Move or upgrade", ":TwPackage:"],
  [":TwBroom: Clean up", ":TwBroom:"],
  [":TwShield: Security", ":TwShield:"],
  [":TwHighVoltage: Urgent", ":TwHighVoltage:"],
  [":TwCalendar: Book or schedule", ":TwCalendar:"],
  ["🔨 Project task", "🔨"],
];
const icon = await tp.system.suggester(icons.map(i => i[0]), icons.map(i => i[1]), false, "Task type");
if (!icon) return;
const text = (await tp.system.prompt("Task", "", false, false))?.trim();
if (!text) return;
const prio = await tp.system.suggester(["No priority", "⏫ High", "🔼 Medium", "🔽 Low"], ["", " ⏫", " 🔼", " 🔽"], false, "Priority");
const tag = await tp.system.suggester(["No tag", "#Work", "#Personal"], ["", " #Work", " #Personal"], false, "Tag");
const due = (await tp.system.prompt("Due date (YYYY-MM-DD, blank for none)", "", false, false))?.trim();
tR += `- [ ] ${icon} ${text}${tag ?? ""}${prio ?? ""}${due ? ` 📅 ${due}` : ""}`;
%>
