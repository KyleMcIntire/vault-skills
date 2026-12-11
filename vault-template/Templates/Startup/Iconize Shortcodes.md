<%*
// Templater startup template for Iconize; it writes nothing and is optional.
// Set up: Settings > Templater > Startup templates, add this file, then turn on
// "Enable startup templates" (a per-device setting, so do it on each machine) and restart Obsidian.
// Iconize turns shortcodes like :TwCalendar: into icons only in Markdown it renders itself, so:
// 1. Notes open at launch render before Iconize has loaded its icon-pack zips and keep the
//    raw text. Once the packs answer, re-render the open notes.
// 2. Text other plugins build never reaches Iconize, such as the backlink under Tasks results,
//    Dataview tables or Bases views. Swap shortcodes there for the same markup Iconize uses.
//    If raw shortcodes show up in another plugin's output, add its container to SURFACES.
const FIX = "iconizeShortcodeFix";
window[FIX]?.disconnect();

const SHORTCODE = /:([A-Z][A-Za-z0-9]{2,}):/g;
const SURFACES = [
  ".tasks-backlink",
  ".block-language-dataview",
  ".block-language-dataviewjs",
  ".bases-view",
  ".workspace-leaf-content[data-type='outline'] .tree-item-inner",
].join(", ");
const iconize = () => app.plugins.plugins["obsidian-icon-folder"];

function iconSpan(name, icon) {
  const size = `${iconize().settings?.fontSize ?? 16}px`;
  const svg = new DOMParser().parseFromString(icon.svgElement, "image/svg+xml").documentElement;
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  const span = createSpan({ cls: "cm-iconize-icon", attr: { "aria-label": name, "data-icon": name, "aria-hidden": "true" } });
  span.style.display = "inline-flex";
  span.style.transform = "translateY(13%)";
  span.append(document.importNode(svg, true));
  return span;
}

function swap(root) {
  const api = iconize()?.api;
  if (!api) return;
  const nodes = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode()); ) {
    if (n.nodeValue.includes(":") && n.nodeValue.match(SHORTCODE) && !n.parentElement.closest("code, pre, [contenteditable='true']")) nodes.push(n);
  }
  for (const node of nodes) {
    const text = node.nodeValue;
    const frag = document.createDocumentFragment();
    let last = 0;
    for (const m of text.matchAll(SHORTCODE)) {
      const icon = api.getIconByName(m[1]);
      if (!icon) continue;
      frag.append(text.slice(last, m.index), iconSpan(m[1], icon));
      last = m.index + m[0].length;
    }
    if (!last) continue;
    frag.append(text.slice(last));
    node.replaceWith(frag);
  }
}

// Batch added nodes per frame; editor typing adds many, but only these surfaces are scanned.
let pending = new Set();
let queued = false;
const observer = new MutationObserver(mutations => {
  for (const m of mutations) for (const el of m.addedNodes) {
    const target = el.nodeType === 3 ? el.parentElement : el;
    if (!(target instanceof HTMLElement)) continue;
    const surface = target.closest(SURFACES);
    if (surface) pending.add(surface);
    else target.querySelectorAll(SURFACES).forEach(s => pending.add(s));
  }
  if (!pending.size || queued) return;
  queued = true;
  requestAnimationFrame(() => {
    const roots = pending;
    pending = new Set();
    queued = false;
    roots.forEach(swap);
  });
});
observer.observe(document.body, { childList: true, subtree: true });
window[FIX] = observer;

// Packs load one by one (the Twemoji zip last), so for the first minute redraw any open note
// still showing a shortcode Iconize can now resolve. Each note is redrawn at most 3 times.
function resolvableRaw(root, api) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode()); ) {
    if (!n.nodeValue.includes(":") || n.parentElement.closest(`code, pre, .cm-active, ${SURFACES}`)) continue;
    for (const m of n.nodeValue.matchAll(SHORTCODE)) if (api.getIconByName(m[1])) return true;
  }
  return false;
}
const redraws = new WeakMap();
const started = Date.now();
const timer = window.setInterval(() => {
  if (Date.now() - started > 60000) return window.clearInterval(timer);
  const api = iconize()?.api;
  if (!api) return;
  for (const leaf of app.workspace.getLeavesOfType("markdown")) {
    const count = redraws.get(leaf) ?? 0;
    if (count >= 3 || !resolvableRaw(leaf.view.containerEl, api)) continue;
    redraws.set(leaf, count + 1);
    if (leaf.view.getMode?.() === "preview") leaf.view.previewMode.rerender(true);
    else app.workspace.updateOptions();
  }
  document.querySelectorAll(SURFACES).forEach(swap);
}, 500);
-%>
